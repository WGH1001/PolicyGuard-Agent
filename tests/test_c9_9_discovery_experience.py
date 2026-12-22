# -*- coding: utf-8 -*-
"""C9.9 · 政策发现会话级临时结果、不再推荐清单撤回、全国省市库与精准度优化（100% 离线）。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
import yaml

from backend import auth as auth_mod
from backend import models as m
from backend.schemas import DiscoveryAiSearchIn
from backend.services.policy_discovery import (
    clear_ai_pending_candidates,
    list_discovery_candidates,
    run_channel_patrol,
)
from backend.services.policy_discovery_agent import run_ai_policy_discovery
from core.llm_gateway import LLMResponse
from core.policy_fetcher import fetch_and_extract_policy
from scripts.migrate_c9_9_regions import migrate as migrate_c9_9_regions

ROOT = Path(__file__).resolve().parents[1]


class _StreamResp:
    def __init__(self, status_code: int, headers: dict, body: bytes):
        self.status_code = status_code
        self.headers = headers
        self.content = body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def iter_bytes(self):
        yield self.content


class _StreamClient:
    def __init__(self, handler, **kwargs):
        self._handler = handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def stream(self, method: str, url: str, **kwargs):
        return self._handler(method, url, **kwargs)


class _SimpleGetClient:
    def __init__(self, handler, **kwargs):
        self._handler = handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def get(self, url: str, **kwargs):
        return self._handler('GET', url, **kwargs)


class _MockLlm:
    def __init__(self, replies: list[str]):
        self.replies = list(replies)
        self.calls: list[dict] = []
        self._hook = None

    def set_usage_hook(self, cb):
        self._hook = cb

    def chat(self, messages, *, model_tier='flash', reasoning_effort=None, temperature=0.1):
        self.calls.append({'messages': messages, 'reasoning_effort': reasoning_effort})
        txt = self.replies.pop(0) if self.replies else '{}'
        if self._hook is not None:
            self._hook({
                'model_name': 'mock-flash',
                'call_type': 'chat',
                'prompt_tokens': 50,
                'completion_tokens': 25,
                'total_tokens': 75,
                'estimated_cost': None,
                'currency': 'CNY',
                'pricing_matched': False,
                'usage_estimated': False,
            })
        return LLMResponse(content=txt, model='mock-flash', prompt_tokens=50, completion_tokens=25)


def _seed_admin_b(session_factory) -> tuple[str, int, int]:
    with session_factory() as session:
        t = session.query(m.Tenant).first()
        tid = int(t.id)
        u = session.query(m.User).filter_by(username='admin_b').first()
        if u is None:
            u = m.User(
                username='admin_b',
                display_name='第二管理员',
                role='admin',
                tenant_id=tid,
                password_hash=auth_mod.hash_password('AdminBPass9!'),
                is_active=True,
                token_version=1,
            )
            session.add(u)
            session.commit()
            session.refresh(u)
        tok = auth_mod.create_token('admin_b', 'admin', tid, user_id=int(u.id), token_version=int(u.token_version))
        return tok, int(u.id), tid


def test_c9_9_regions_migration_idempotent_and_preserves_existing(tmp_path: Path) -> None:
    db_file = tmp_path / 'c9_9_regions.db'
    db_url = f'sqlite:///{db_file.as_posix()}'
    eng = create_engine(db_url)
    m.Region.__table__.create(bind=eng, checkfirst=True)
    with eng.begin() as conn:
        conn.execute(
            m.Region.__table__.insert().values(
                region_code='110000',
                region_name='北京市',
                parent_code='000000',
                level='provincial',
                aliases='CUSTOM_KEEP_ALIAS',
            )
        )
    eng.dispose()

    r1 = migrate_c9_9_regions(db_url)
    assert r1['total_after'] >= 360
    assert r1['inserted'] == r1['total_after'] - 1
    assert r1['skipped'] == 1

    r2 = migrate_c9_9_regions(db_url)
    assert r2['inserted'] == 0
    assert r2['skipped'] == r1['total_after']
    assert r2['total_after'] == r1['total_after']

    eng2 = create_engine(db_url)
    from sqlalchemy.orm import Session
    with Session(eng2) as s:
        bj = s.get(m.Region, '110000')
        assert bj is not None and bj.aliases == 'CUSTOM_KEEP_ALIAS'
        assert s.get(m.Region, '000000') is not None
        assert s.get(m.Region, '440300') is not None
        assert s.get(m.Region, '320500') is not None
        provs = s.query(m.Region).filter_by(level='provincial').count()
        assert provs == 31
    eng2.dispose()


def test_c9_9_ai_session_isolation_replace_no_blacklist_and_rollback(
    session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = tmp_path / 'c9_9_storage'
    storage.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage))
    monkeypatch.setenv('DISCOVERY_SEARCH_PROVIDER', 'searxng')
    monkeypatch.setenv('DISCOVERY_SEARCH_ENDPOINT', 'http://searxng.internal:8080/search')

    with session_factory() as session:
        migrate_c9_9_regions(session.bind)
        adm_a = session.query(m.User).filter_by(username='admin').first()
        aid, atid = int(adm_a.id), int(adm_a.tenant_id)
    _, bid, btid = _seed_admin_b(session_factory)

    actor_a = {'sub': 'admin', 'role': 'admin', 'uid': aid, 'tenant_id': atid}
    actor_b = {'sub': 'admin_b', 'role': 'admin', 'uid': bid, 'tenant_id': btid}

    html_a1 = (
        '<html><head><title>深圳市2027年软件研发资助通知</title></head>'
        '<body><h1>深圳市2027年软件研发资助通知</h1>'
        '<p>发文机关：深圳市工业和信息化局 发布日期：2026-12-01</p>'
        '<p>深工信发〔2026〕10号。第一条 为推动深圳市软件和信息技术服务业高质量发展，支持符合条件的软件和网络安全企业加大核心技术研发投入，'
        '按经核定研发费用的比例给予专项资助，单项补助最高不超过300万元人民币，申报条件及材料要求详见本指南正文说明，申报截止：2027-06-30。</p>'
        '</body></html>'
    ).encode('utf-8')
    html_b1 = (
        '<html><head><title>北京市网络安全专项资助指南</title></head>'
        '<body><h1>北京市网络安全专项资助指南</h1>'
        '<p>发文机关：北京市科学技术委员会 发布日期：2026-12-02</p>'
        '<p>京科发〔2026〕11号。第一条 为加快北京市网络安全与数据安全关键技术攻关和产业化落地，支持本市注册的科技型中小企业和高新技术企业申报专项课题，'
        '资助金额最高不超过200万元人民币，具体评审流程和验收要求按本指南执行，申报截止：2027-07-31。</p>'
        '</body></html>'
    ).encode('utf-8')
    proxy_a_calls: list[str] = []

    def proxy_a(_m, url, **kw):
        proxy_a_calls.append(str(kw.get('params', {}).get('q') or url))
        return SimpleNamespace(
            status_code=200,
            headers={'content-type': 'application/json'},
            content=json.dumps({
                'results': [{'url': 'https://gxj.sz.gov.cn/sz_2027.html', 'title': '深圳市软件资助'}]
            }).encode('utf-8'),
        )

    def proxy_b(_m, _url, **_kw):
        return SimpleNamespace(
            status_code=200,
            headers={'content-type': 'application/json'},
            content=json.dumps({
                'results': [{'url': 'https://kw.beijing.gov.cn/bj_sec.html', 'title': '北京网安'}]
            }).encode('utf-8'),
        )

    routes = {
        'https://gxj.sz.gov.cn/sz_2027.html': _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, html_a1),
        'https://kw.beijing.gov.cn/bj_sec.html': _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, html_b1),
    }
    monkeypatch.setattr('backend.services.policy_discovery_agent.load_discovery_channels', lambda: [
        {
            'channel_id': 'NAT-TEST', 'source_id': 'SRC-NAT-TEST', 'source_name': '国家测试栏目',
            'region_code': '000000', 'region_name': '全国', 'level': 'national',
            'default_policy_type': '产业扶持', 'list_url': 'https://www.gov.cn/list.html', 'enabled': True,
        },
        {
            'channel_id': 'BJ-TEST', 'source_id': 'SRC-BJ-TEST', 'source_name': '北京测试栏目',
            'region_code': '110000', 'region_name': '北京市', 'level': 'provincial',
            'default_policy_type': '研发创新', 'list_url': 'https://kw.beijing.gov.cn/list.html', 'enabled': True,
        },
    ])
    routes['https://www.gov.cn/list.html'] = _StreamResp(200, {'content-type': 'text/html'}, b'<html><body><a href="/other.html">unrelated</a></body></html>')
    routes['https://kw.beijing.gov.cn/list.html'] = _StreamResp(200, {'content-type': 'text/html'}, b'<html><body><a href="/other2.html">unrelated</a></body></html>')

    with session_factory() as session:
        # 预置共享 channel_patrol / ignored / dup ignored 记录
        now = m._utc_now()
        session.add(m.PolicyDiscoveryRun(
            run_id='DRUN-SHARED', run_type='channel_patrol', status='completed', triggered_by='admin', started_at=now,
        ))
        session.flush()
        session.add_all([
            m.PolicyDiscoveryCandidate(
                candidate_id='DCAND-PATROL', run_id='DRUN-SHARED', discovery_mode='channel_patrol',
                source_url='https://www.gov.cn/patrol.html', verification_status='verified',
                dup_status='new', status='pending', title='共享巡检候选', created_at=now, updated_at=now,
            ),
            m.PolicyDiscoveryCandidate(
                candidate_id='DCAND-IGN-NEW', run_id='DRUN-SHARED', discovery_mode='channel_patrol',
                source_url='https://www.gov.cn/ign_new.html', verification_status='verified',
                dup_status='new', status='ignored', title='主动不再推荐', created_at=now, updated_at=now,
            ),
            m.PolicyDiscoveryCandidate(
                candidate_id='DCAND-IGN-DUP', run_id='DRUN-SHARED', discovery_mode='channel_patrol',
                source_url='https://www.gov.cn/ign_dup.html', verification_status='verified',
                dup_status='duplicate_url', status='ignored', title='自动查重重复行', created_at=now, updated_at=now,
            ),
        ])
        session.commit()

        # 管理员 A 搜 440300（深圳市，跨省无本地栏目 -> 仅辅助国家级 000000 栏目）
        res_a1 = run_ai_policy_discovery(
            session,
            query='软件研发资助',
            region_codes=['440300'],
            max_candidates=20,
            actor=actor_a,
            llm_client=_MockLlm([
                json.dumps({'region_codes': ['440300'], 'keywords': ['软件', '资助'], 'search_queries': ['软件研发资助']}),
                json.dumps({'title': '深圳市2027年软件研发资助通知', 'region_code': '440300', 'policy_type': '研发创新'}),
            ]),
            resolver=lambda _h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _StreamClient(lambda _m, u, **_k: routes[u], **kw),
            proxy_http_client_factory=lambda **kw: _SimpleGetClient(proxy_a, **kw),
        )
        session.commit()
        assert len(res_a1['candidates']) == 1
        cid_a1 = res_a1['candidates'][0]['candidate_id']
        assert res_a1['candidates'][0]['region_code'] == '440300'
        assert any('深圳市' in q for q in proxy_a_calls)
        cache_dir = storage / 'discovery_cache'
        assert list(cache_dir.glob(f'{cid_a1}*'))

        # 管理员 B 搜北京
        res_b = run_ai_policy_discovery(
            session,
            query='网络安全专项',
            region_codes=['110000'],
            actor=actor_b,
            llm_client=_MockLlm([
                json.dumps({'region_codes': ['110000'], 'keywords': ['网络安全'], 'search_queries': ['北京 网络安全']}),
                json.dumps({'title': '北京市网络安全专项资助指南', 'region_code': '110000', 'policy_type': '财政补贴'}),
            ]),
            resolver=lambda _h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _StreamClient(lambda _m, u, **_k: routes[u], **kw),
            proxy_http_client_factory=lambda **kw: _SimpleGetClient(proxy_b, **kw),
        )
        session.commit()
        cid_b = res_b['candidates'][0]['candidate_id']
        assert list(cache_dir.glob(f'{cid_b}*'))

        # 归属可见性 & ignored_count 仅计 dup_status='new'
        list_a = list_discovery_candidates(session, status='pending', current_user_sub='admin')
        cids_a = {i['candidate_id'] for i in list_a['items']}
        assert cid_a1 in cids_a and 'DCAND-PATROL' in cids_a and cid_b not in cids_a
        assert list_a['ignored_count'] == 1
        assert list_a['ai_pending_count'] == 1

        # 事务回滚保护：clear_ai_pending_candidates 不提前删盘
        cleared_rb = clear_ai_pending_candidates(session, owner_sub='admin')
        assert cleared_rb == 1
        session.rollback()
        assert list(cache_dir.glob(f'{cid_a1}*'))
        assert session.query(m.PolicyDiscoveryCandidate).filter_by(candidate_id=cid_a1).first() is not None

        # 管理员 A 重搜（clear_previous_pending=True）：替换本人旧缓存、不拉黑同 URL、不误删 B 与共享记录
        res_a2 = run_ai_policy_discovery(
            session,
            query='苏州工业园区软件资助',
            region_codes=['苏州工业园区'],
            actor=actor_a,
            llm_client=_MockLlm([
                json.dumps({'keywords': ['软件', '资助'], 'search_queries': ['软件资助']}),
                json.dumps({'title': '深圳市2027年软件研发资助通知', 'region_code': '320500', 'policy_type': '研发创新'}),
            ]),
            resolver=lambda _h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _StreamClient(lambda _m, u, **_k: routes[u], **kw),
            proxy_http_client_factory=lambda **kw: _SimpleGetClient(proxy_a, **kw),
        )
        session.commit()
        assert '苏州工业园区' in res_a2['plan']['search_queries'][0]
        assert not list(cache_dir.glob(f'{cid_a1}*'))
        assert session.query(m.PolicyDiscoveryCandidate).filter_by(candidate_id=cid_a1).first() is None
        # 同一 URL 可再次发现（未拉黑）
        assert len(res_a2['candidates']) == 1
        # B 与共享记录完好无损
        assert session.query(m.PolicyDiscoveryCandidate).filter_by(candidate_id=cid_b).first() is not None
        assert list(cache_dir.glob(f'{cid_b}*'))
        assert session.query(m.PolicyDiscoveryCandidate).filter_by(candidate_id='DCAND-PATROL').first() is not None
        assert session.query(m.PolicyDiscoveryCandidate).filter_by(candidate_id='DCAND-IGN-NEW').first() is not None


def test_c9_9_logout_clear_ai_batch_ignore_restore_and_rbac(
    client,
    session_factory,
    admin_token,
    reviewer_token,
    reader_token,
    auth_headers,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = tmp_path / 'c9_9_api_storage'
    storage.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage))
    tok_b, _, _ = _seed_admin_b(session_factory)

    with session_factory() as session:
        now = m._utc_now()
        session.add_all([
            m.PolicyDiscoveryRun(run_id='DRUN-A-AI', run_type='ai_discovery', status='completed', triggered_by='admin', started_at=now),
            m.PolicyDiscoveryRun(run_id='DRUN-B-AI', run_type='ai_discovery', status='completed', triggered_by='admin_b', started_at=now),
            m.PolicyDiscoveryRun(run_id='DRUN-P', run_type='channel_patrol', status='completed', triggered_by='admin', started_at=now),
        ])
        session.flush()
        cache_dir = storage / 'discovery_cache'
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / 'DCAND-A.html').write_text('a', encoding='utf-8')
        (cache_dir / 'DCAND-B.html').write_text('b', encoding='utf-8')
        (cache_dir / 'DCAND-P1.html').write_text('p1', encoding='utf-8')
        session.add_all([
            m.PolicyDiscoveryCandidate(
                candidate_id='DCAND-A', run_id='DRUN-A-AI', discovery_mode='ai_discovery',
                source_url='https://www.gov.cn/a.html', verification_status='verified',
                dup_status='new', status='pending', storage_temp_key='discovery_cache/DCAND-A.html',
                title='A临时候选', created_at=now, updated_at=now,
            ),
            m.PolicyDiscoveryCandidate(
                candidate_id='DCAND-B', run_id='DRUN-B-AI', discovery_mode='ai_discovery',
                source_url='https://www.gov.cn/b.html', verification_status='verified',
                dup_status='new', status='pending', storage_temp_key='discovery_cache/DCAND-B.html',
                title='B临时候选', created_at=now, updated_at=now,
            ),
            m.PolicyDiscoveryCandidate(
                candidate_id='DCAND-P1', run_id='DRUN-P', discovery_mode='channel_patrol',
                source_url='https://www.gov.cn/p1.html', verification_status='verified',
                dup_status='new', status='pending', storage_temp_key='discovery_cache/DCAND-P1.html',
                title='巡检政策一', created_at=now, updated_at=now,
            ),
            m.PolicyDiscoveryCandidate(
                candidate_id='DCAND-P2', run_id='DRUN-P', discovery_mode='channel_patrol',
                source_url='https://www.gov.cn/p2.html', verification_status='verified',
                dup_status='new', status='pending', title='巡检政策二', created_at=now, updated_at=now,
            ),
        ])
        session.commit()

    # 非管理员 403；禁传 tenant_id
    for ep, payload in (
        ('/api/sources/discovery/candidates/clear-ai', {}),
        ('/api/sources/discovery/candidates/batch-ignore', {'candidate_ids': ['DCAND-P1']}),
        ('/api/sources/discovery/candidates/batch-restore', {'candidate_ids': ['DCAND-P1']}),
        ('/api/sources/discovery/candidates/DCAND-P1/restore', {}),
    ):
        assert client.post(ep, json=payload, headers=auth_headers(reader_token)).status_code == 403
        assert client.post(ep, json=payload, headers=auth_headers(reviewer_token)).status_code == 403
    assert client.post('/api/sources/discovery/candidates/clear-ai?tenant_id=1', json={}, headers=auth_headers(admin_token)).status_code == 422

    # 匿名/reader/reviewer 登出恒 200
    assert client.post('/api/auth/logout').status_code == 200
    assert client.post('/api/auth/logout', headers=auth_headers(reader_token)).status_code == 200
    assert client.post('/api/auth/logout', headers=auth_headers(reviewer_token)).status_code == 200

    # admin 登出仅清本人 AI pending 与缓存，不清 B 与巡检
    r_out = client.post('/api/auth/logout', headers=auth_headers(admin_token))
    assert r_out.status_code == 200 and r_out.json()['cleared_ai_candidates'] == 1
    assert not (storage / 'discovery_cache' / 'DCAND-A.html').exists()
    assert (storage / 'discovery_cache' / 'DCAND-B.html').exists()

    # admin_b clear-ai 接口清理 B
    r_clr = client.post('/api/sources/discovery/candidates/clear-ai', json={}, headers=auth_headers(tok_b))
    assert r_clr.status_code == 200 and r_clr.json()['cleared_count'] == 1
    assert not (storage / 'discovery_cache' / 'DCAND-B.html').exists()

    # 批量不再推荐 -> 撤回单条（非 ignored 报 409）-> 批量撤回 -> 写 unblock 审计 -> 巡检可重新发现
    assert client.post('/api/sources/discovery/candidates/DCAND-P1/restore', headers=auth_headers(admin_token)).status_code == 409
    r_bi = client.post(
        '/api/sources/discovery/candidates/batch-ignore',
        json={'candidate_ids': ['DCAND-P1', 'DCAND-P2']},
        headers=auth_headers(admin_token),
    )
    assert r_bi.status_code == 200 and r_bi.json()['ignored_count'] == 2
    assert not (storage / 'discovery_cache' / 'DCAND-P1.html').exists()

    r_res1 = client.post('/api/sources/discovery/candidates/DCAND-P1/restore', headers=auth_headers(admin_token))
    assert r_res1.status_code == 200 and r_res1.json()['ok'] is True

    r_bres = client.post(
        '/api/sources/discovery/candidates/batch-restore',
        json={'candidate_ids': ['DCAND-P2', 'DCAND-MISSING']},
        headers=auth_headers(admin_token),
    )
    assert r_bres.status_code == 200
    assert r_bres.json()['restored_count'] == 1 and r_bres.json()['skipped_count'] == 1

    with session_factory() as session:
        unblock_logs = session.query(m.AuditLog).filter_by(action='policy_discovery_unblock').all()
        assert len(unblock_logs) == 2

        # 撤回后 run_channel_patrol 可重新抓回 p1.html
        p1_html = (
            '<html><head><title>关于推进工业软件创新发展的通知</title></head>'
            '<body><h1>关于推进工业软件创新发展的通知</h1>'
            '<p>发文机关：工业和信息化部 发布日期：2026-12-05</p>'
            '<p>国工信发〔2026〕9号。第一条 为加快工业软件核心产品研发攻关与行业示范应用，支持符合条件的软件企业申报重点专项，'
            '按研发投入给予最高不超过100万元资金补贴，各有关单位应按本通知要求组织材料报送，申报截止：2027-08-31。</p>'
            '</body></html>'
        ).encode('utf-8')
        list_html = '<html><body><a href="/p1.html">关于推进工业软件创新发展的通知</a></body></html>'.encode('utf-8')
        patrol_routes = {
            'https://www.gov.cn/list_restore.html': _StreamResp(200, {'content-type': 'text/html'}, list_html),
            'https://www.gov.cn/p1.html': _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, p1_html),
        }
        res_patrol = run_channel_patrol(
            session,
            channels_override=[{
                'channel_id': 'NAT-R', 'source_id': 'SRC-NAT-R', 'source_name': '国家撤回测试',
                'region_code': '000000', 'region_name': '全国', 'level': 'national',
                'default_policy_type': '产业扶持', 'list_url': 'https://www.gov.cn/list_restore.html', 'enabled': True,
            }],
            resolver=lambda _h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _StreamClient(lambda _m, u, **_k: patrol_routes[u], **kw),
        )
        session.commit()
        assert res_patrol['run']['new_candidates_count'] == 1


def test_c9_9_limits_zero_match_index_page_and_searxng_config(
    session_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. max_candidates 无 50 条人为硬上限（100 放行），0 仍拦截
    ok_in = DiscoveryAiSearchIn(query='高企补贴', max_candidates=100)
    assert ok_in.max_candidates == 100
    with pytest.raises(ValidationError):
        DiscoveryAiSearchIn(query='高企补贴', max_candidates=0)

    # 2. index_page_rejected 拦截纯导航索引页；不误杀带文号/实质条款的政策正文
    idx_pages = {
        'https://www.beijing.gov.cn/idx1.html': (
            '<html><head><title>政策文件 - 北京市人民政府门户网站</title></head>'
            '<body><h1>政策文件</h1><p>本栏目集中展示各类规范性与部门文件链接列表信息供查询浏览使用。</p>' * 5 + '</body></html>'
        ).encode('utf-8'),
        'https://www.gd.gov.cn/idx2.html': (
            '<html><head><title>其他政策文件—广东省人民政府</title></head>'
            '<body><p>其他政策文件汇总导航，请点击左侧栏目按年份与发布机关筛选查看相关信息。</p>' * 5 + '</body></html>'
        ).encode('utf-8'),
        'https://www.zj.gov.cn/real.html': (
            '<html><head><title>政务公开 - 浙江省人民政府</title></head>'
            '<body><p>发文机关：浙江省科学技术厅 发布日期：2026-12-06。浙科发〔2026〕88号。'
            '第一条 为支持浙江省软件和信息技术服务业企业开展关键核心技术攻关，符合条件的企业按规定享受研发费用专项补贴，'
            '单项支持最高不超过200万元人民币，具体申报条件、申报时间和验收管理要求按本通知相关规定执行。</p></body></html>'
        ).encode('utf-8'),
    }
    for u in ('https://www.beijing.gov.cn/idx1.html', 'https://www.gd.gov.cn/idx2.html'):
        res = fetch_and_extract_policy(
            u,
            resolver=lambda _h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _StreamClient(
                lambda _m, target, **_k: _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, idx_pages[target]),
                **kw,
            ),
        )
        assert res['ok'] is False and res['verification_status'] == 'parse_failed'
        assert 'index_page_rejected' in (res['verification_error'] or '')

    res_real = fetch_and_extract_policy(
        'https://www.zj.gov.cn/real.html',
        resolver=lambda _h: ['114.114.114.114'],
        http_client_factory=lambda **kw: _StreamClient(
            lambda _m, target, **_k: _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, idx_pages[target]),
            **kw,
        ),
    )
    assert res_real['ok'] is True and res_real['verification_status'] == 'verified'

    # 3. 工具 A 严格仅命中得分 > 0 链接（无命中时返回 0 条而非偏题前 3 条）
    monkeypatch.delenv('DISCOVERY_SEARCH_ENDPOINT', raising=False)
    monkeypatch.delenv('DISCOVERY_SEARCH_API_KEY', raising=False)
    monkeypatch.setattr('backend.services.policy_discovery_agent.load_discovery_channels', lambda: [{
        'channel_id': 'NAT-ZERO', 'source_id': 'SRC-NAT-ZERO', 'source_name': '国家零命中测试',
        'region_code': '000000', 'region_name': '全国', 'level': 'national',
        'default_policy_type': '产业扶持', 'list_url': 'https://www.gov.cn/zero.html', 'enabled': True,
    }])
    zero_list = (
        '<html><body>'
        '<a href="/news/1.html">秋季水利防汛工作会议报道汇总</a>'
        '<a href="/news/2.html">城市园林绿化养护标准公示</a>'
        '<a href="/news/3.html">校园食品安全检查通报</a>'
        '</body></html>'
    ).encode('utf-8')
    with session_factory() as session:
        adm = session.query(m.User).filter_by(username='admin').first()
        llm_zero = _MockLlm([
            json.dumps({'region_codes': ['000000'], 'keywords': ['量子芯片', '算力券']}),
            json.dumps({'title': 'SHOULD_NOT_CALL_STEP4'}),
        ])
        res_zero = run_ai_policy_discovery(
            session,
            query='量子芯片算力券补贴',
            actor={'sub': 'admin', 'role': 'admin', 'uid': int(adm.id), 'tenant_id': int(adm.tenant_id)},
            llm_client=llm_zero,
            resolver=lambda _h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _StreamClient(
                lambda _m, _u, **_k: _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, zero_list),
                **kw,
            ),
        )
        session.commit()
        assert res_zero['run']['fetched_count'] == 0
        assert res_zero['skipped_llm_extract'] is True
        assert len(llm_zero.calls) == 1

    # 4. 动态预算告警文本校验
    ticks = iter([0.0, 300.0, 300.0])
    with session_factory() as session:
        adm = session.query(m.User).filter_by(username='admin').first()
        res_b = run_ai_policy_discovery(
            session,
            query='算力补贴',
            actor={'sub': 'admin', 'role': 'admin', 'uid': int(adm.id), 'tenant_id': int(adm.tenant_id)},
            llm_client=_MockLlm([json.dumps({'region_codes': ['000000'], 'keywords': ['算力']})]),
            budget_seconds=240.0,
            time_fn=lambda: next(ticks, 300.0),
        )
        session.commit()
        assert res_b['truncated'] is True
        assert any('240s' in str(a.get('error') or '') for a in res_b['run']['alerts'])

    # 5. SearXNG 引擎配置校验
    sx_path = ROOT / 'deploy/searxng/settings.yml'
    if sx_path.is_file():
        sx_data = yaml.safe_load(sx_path.read_text(encoding='utf-8'))
        eng_map = {e['name']: bool(e.get('disabled')) for e in sx_data.get('engines', [])}
        assert eng_map.get('bing') is False
        assert eng_map.get('baidu') is True
        assert eng_map.get('sogou') is True
        assert eng_map.get('360search') is True


def test_c9_9_frontend_markers() -> None:
    dp = ROOT / 'frontend/src/components/DiscoveryPanel.vue'
    if dp.is_file():
        txt = dp.read_text(encoding='utf-8')
        for marker in (
            '不再推荐清单',
            '清空本次结果',
            '勾选批量不再推荐',
            '撤回（恢复推荐）',
            '批量撤回',
            'el-popconfirm',
            'allow-create',
            ':persistent="false"',
            'isImportable',
            'isRowCheckable',
        ):
            assert marker in txt, marker
    app = ROOT / 'frontend/src/App.vue'
    if app.is_file():
        assert 'authApi.logout()' in app.read_text(encoding='utf-8')
    comp = ROOT / 'frontend/components.d.ts'
    if comp.is_file():
        assert 'ElPopconfirm' in comp.read_text(encoding='utf-8')
