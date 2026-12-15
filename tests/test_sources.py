# -*- coding: utf-8 -*-
"""C3 · 官方来源台账、域名白名单、SSRF/Fake-IP/302 重定向防绕过与失败保底（100% 离线）。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine, text

from backend import models as m
from backend.services.source import check_source_connectivity
from core.source_guard import SourceGuardError, probe_source_url, validate_source_url
from scripts.migrate_c3_sources import migrate as migrate_c3


class _FakeHttpClient:
    def __init__(self, responses: list, recorded_kwargs: list[dict], **kwargs):
        recorded_kwargs.append(dict(kwargs))
        self._responses = responses

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def get(self, url: str):
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_migrate_c3_sqlite_idempotent_and_backfills(tmp_path: Path) -> None:
    db_file = tmp_path / 'legacy_c3.db'
    db_url = f'sqlite:///{db_file.as_posix()}'
    eng = create_engine(db_url)
    with eng.begin() as conn:
        conn.execute(text(
            'CREATE TABLE policy_sources ('
            'source_id VARCHAR(64) PRIMARY KEY, source_name VARCHAR(256) NOT NULL, '
            'source_type VARCHAR(64), publisher VARCHAR(256), source_url TEXT, '
            'access_mode VARCHAR(64), level VARCHAR(32), region_scope VARCHAR(64), '
            'owner VARCHAR(64), status VARCHAR(32), update_frequency VARCHAR(64), '
            'last_checked DATE, notes TEXT, origin VARCHAR(32), '
            'created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)'
        ))
        conn.execute(text(
            "INSERT INTO policy_sources (source_id, source_name, last_checked, created_at, updated_at) "
            "VALUES ('S1', '官网', '2026-10-01', '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
        ))
    eng.dispose()

    first = migrate_c3(db_url)
    assert len(first['added_columns']) == 4
    assert first['backfilled_success'] == 1

    second = migrate_c3(db_url)
    assert second['added_columns'] == []
    assert second['backfilled_success'] == 0

    eng2 = create_engine(db_url)
    with eng2.connect() as conn:
        row = conn.execute(text('SELECT last_check_status, last_success_at FROM policy_sources WHERE source_id=\'S1\'')).fetchone()
        assert row[0] == 'ok'
        assert row[1] is not None
    eng2.dispose()


def test_source_domain_ssrf_redirect_and_fake_ip_guards() -> None:
    # 合法官方域名放行
    assert validate_source_url('https://www.beijing.gov.cn/zhengce/') == 'https://www.beijing.gov.cn/zhengce/'
    assert validate_source_url('https://www.tsinghua.edu.cn/') == 'https://www.tsinghua.edu.cn/'

    # 非官方商业/公众号域名 -> unofficial_source_domain
    for bad_dom in ('https://chacewang.com/policy', 'https://mp.weixin.qq.com/s/abc', 'https://example.com/a'):
        with pytest.raises(SourceGuardError) as ei:
            validate_source_url(bad_dom)
        assert ei.value.code == 'unofficial_source_domain'

    # SSRF 私网/回环/IP 字面量 -> unsafe_source_url
    for bad_ip in (
        'http://127.0.0.1/a',
        'http://169.254.169.254/latest/meta-data',
        'http://10.0.0.1/',
        'http://192.168.1.1/',
        'http://localhost:8080/',
        'file:///etc/passwd',
    ):
        with pytest.raises(SourceGuardError) as ei:
            validate_source_url(bad_ip)
        assert ei.value.code == 'unsafe_source_url'

    # Fake-IP 198.18.0.0/15 检测
    kwargs_log: list[dict] = []
    fake_res = probe_source_url(
        'https://www.beijing.gov.cn/',
        resolver=lambda _h: ['198.18.1.50'],
        http_client_factory=lambda **kw: _FakeHttpClient([], kwargs_log, **kw),
    )
    assert fake_res['ok'] is False
    assert fake_res['status'] == 'fake_ip'
    assert 'fake-ip-filter' in fake_res['error']
    assert kwargs_log == []  # DNS 拦截前不发 HTTP 请求

    # 302 跳转至内网 / 非官方域 -> 强制 follow_redirects=False 并拦截
    for redir_target in ('http://127.0.0.1/secret', 'https://chacewang.com/hijack'):
        kw_log: list[dict] = []
        resp_queue = [SimpleNamespace(status_code=302, headers={'location': redir_target})]
        r = probe_source_url(
            'https://www.beijing.gov.cn/entry',
            resolver=lambda _h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _FakeHttpClient(resp_queue, kw_log, **kw),
        )
        assert r['ok'] is False
        assert r['status'] == 'ssrf_blocked'
        assert kw_log[0]['trust_env'] is False
        assert kw_log[0]['follow_redirects'] is False


def test_source_api_rbac_and_failure_preserves_last_success(
    client, session_factory, admin_token, reviewer_token, reader_token, auth_headers,
) -> None:
    ah = auth_headers(admin_token)
    rh = auth_headers(reviewer_token)
    uh = auth_headers(reader_token)

    # 非官方域名与 SSRF 在 API 层返回 422
    r_dom = client.post('/api/sources', json={'source_name': '查策网', 'source_url': 'https://chacewang.com'}, headers=ah)
    assert r_dom.status_code == 422
    assert r_dom.json()['detail']['code'] == 'unofficial_source_domain'

    r_ssrf = client.post('/api/sources', json={'source_name': '内网', 'source_url': 'http://127.0.0.1/a'}, headers=ah)
    assert r_ssrf.status_code == 422
    assert r_ssrf.json()['detail']['code'] == 'unsafe_source_url'

    # tenant_id 注入拦截
    assert client.get('/api/sources?tenant_id=2', headers=uh).status_code == 422

    # 登记合法官方来源
    created = client.post(
        '/api/sources',
        json={
            'source_name': '北京市科委官网',
            'source_url': 'https://kw.beijing.gov.cn/',
            'level': 'provincial',
            'region_scope': '北京市',
        },
        headers=ah,
    )
    assert created.status_code == 201
    sid = created.json()['source_id']

    # reader / reviewer 只读，写操作与检查一律 403
    assert client.get('/api/sources', headers=uh).status_code == 200
    for hdr in (rh, uh):
        assert client.post('/api/sources', json={'source_name': '越权'}, headers=hdr).status_code == 403
        assert client.patch(f'/api/sources/{sid}', json={'notes': '改'}, headers=hdr).status_code == 403
        assert client.post(f'/api/sources/{sid}/check', headers=hdr).status_code == 403

    # PATCH 修改 URL 同样重过域名校验
    bad_edit = client.patch(f'/api/sources/{sid}', json={'source_url': 'https://mp.weixin.qq.com/s/1'}, headers=ah)
    assert bad_edit.status_code == 422
    assert bad_edit.json()['detail']['code'] == 'unofficial_source_domain'

    # 失败不覆盖上次成功记录（100% 离线 mock）
    with session_factory() as s:
        kw_ok: list[dict] = []
        ok_res = check_source_connectivity(
            s, sid,
            actor={'sub': 'admin', 'role': 'admin', 'tenant_id': 1},
            resolver=lambda _h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _FakeHttpClient([SimpleNamespace(status_code=200, headers={})], kw_ok, **kw),
        )
        s.commit()
        assert ok_res['ok'] is True
        saved_last_checked = ok_res['source']['last_checked']
        saved_last_success_at = ok_res['source']['last_success_at']
        assert saved_last_checked is not None and saved_last_success_at is not None
        assert kw_ok[0]['trust_env'] is False and kw_ok[0]['follow_redirects'] is False

        # 随后源站超时 -> unreachable，last_checked 与 last_success_at 不变
        kw_to: list[dict] = []
        to_res = check_source_connectivity(
            s, sid,
            actor={'sub': 'admin', 'role': 'admin', 'tenant_id': 1},
            resolver=lambda _h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _FakeHttpClient([httpx.ReadTimeout('timeout')], kw_to, **kw),
        )
        s.commit()
        assert to_res['ok'] is False
        assert to_res['check_status'] == 'unreachable'
        assert to_res['source']['last_checked'] == saved_last_checked
        assert to_res['source']['last_success_at'] == saved_last_success_at

        # 随后源站 HTTP 502 -> http_error，last_checked 与 last_success_at 仍不变
        kw_502: list[dict] = []
        err_res = check_source_connectivity(
            s, sid,
            actor={'sub': 'admin', 'role': 'admin', 'tenant_id': 1},
            resolver=lambda _h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _FakeHttpClient([SimpleNamespace(status_code=502, headers={})], kw_502, **kw),
        )
        s.commit()
        assert err_res['ok'] is False
        assert err_res['check_status'] == 'http_error'
        assert err_res['source']['last_checked'] == saved_last_checked
        assert err_res['source']['last_success_at'] == saved_last_success_at

        # Fake-IP 告警同样不覆盖上次成功记录
        fip_res = check_source_connectivity(
            s, sid,
            actor={'sub': 'admin', 'role': 'admin', 'tenant_id': 1},
            resolver=lambda _h: ['198.18.1.50'],
            http_client_factory=lambda **kw: _FakeHttpClient([], [], **kw),
        )
        s.commit()
        assert fip_res['check_status'] == 'fake_ip'
        assert 'fake-ip-filter' in fip_res['error']
        assert fip_res['source']['last_checked'] == saved_last_checked
        assert fip_res['source']['last_success_at'] == saved_last_success_at
