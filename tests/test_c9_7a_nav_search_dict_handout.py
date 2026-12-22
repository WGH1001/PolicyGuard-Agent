# -*- coding: utf-8 -*-
"""C9.7a · 侧栏瘦身、可插拔搜索适配器、文件魔数校验、核心字典明细与一页纸优化（100% 离线）。"""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path

import pytest

from backend import models as m
from backend.services.policy import import_manual_policy
from backend.services.policy_discovery import run_channel_patrol
from backend.services.policy_discovery_agent import (
    _ensure_site_gov_query,
    fetch_search_proxy_results,
)
from core.policy_fetcher import fetch_and_extract_policy

ROOT = Path(__file__).resolve().parents[1]


class _AdapterResp:
    def __init__(self, status_code: int, headers: dict, body: bytes):
        self.status_code = status_code
        self.headers = headers
        self.content = body


class _AdapterHttpClient:
    def __init__(self, handler, recorded_clients: list[dict], recorded_reqs: list[dict], **kwargs):
        recorded_clients.append(dict(kwargs))
        self._handler = handler
        self._reqs = recorded_reqs

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def get(self, url: str, params=None):
        self._reqs.append({'method': 'GET', 'url': url, 'params': params})
        return self._handler('GET', url, params=params, json_body=None)

    def post(self, url: str, json=None):  # noqa: A002
        self._reqs.append({'method': 'POST', 'url': url, 'json': json})
        return self._handler('POST', url, params=None, json_body=json)


def test_file_magic_validation_blocks_disguised_pdf_and_docx() -> None:
    resolver = lambda _h: ['114.114.114.114']
    fake_html_err = b'<!DOCTYPE html><html><head><title>404 Not Found</title></head><body>File missing</body></html>'
    routes = {
        'https://kw.beijing.gov.cn/fake.pdf': _AdapterResp(200, {'content-type': 'application/pdf'}, fake_html_err),
        'https://kw.beijing.gov.cn/fake.docx': _AdapterResp(
            200,
            {'content-type': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'},
            b'<html><body>error page</body></html>',
        ),
    }
    factory = lambda **kw: _AdapterHttpClient(lambda _m, u, **_k: routes[u], [], [], **kw)

    r_pdf = fetch_and_extract_policy('https://kw.beijing.gov.cn/fake.pdf', resolver=resolver, http_client_factory=factory)
    assert r_pdf['ok'] is False
    assert r_pdf['verification_status'] == 'parse_failed'
    assert 'invalid_file_magic' in (r_pdf['verification_error'] or '')

    r_docx = fetch_and_extract_policy('https://kw.beijing.gov.cn/fake.docx', resolver=resolver, http_client_factory=factory)
    assert r_docx['ok'] is False
    assert r_docx['verification_status'] == 'parse_failed'
    assert 'invalid_file_magic' in (r_docx['verification_error'] or '')


def test_pluggable_search_adapters_site_gov_strict_filter_and_secret_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _ensure_site_gov_query('北京  软件\t补贴') == '北京 软件 补贴'
    assert _ensure_site_gov_query('北京 软件 site:beijing.gov.cn') == '北京 软件 site:beijing.gov.cn'
    assert _ensure_site_gov_query('   ') == ''

    # 1. auto 无配置 -> 安全跳过，无网络请求
    monkeypatch.delenv('DISCOVERY_SEARCH_PROVIDER', raising=False)
    monkeypatch.delenv('DISCOVERY_SEARCH_ENDPOINT', raising=False)
    monkeypatch.delenv('DISCOVERY_SEARCH_API_KEY', raising=False)
    links, err = fetch_search_proxy_results('高新技术企业')
    assert links == [] and err is None

    # 2. SearXNG（auto + DISCOVERY_SEARCH_ENDPOINT，统一放行官方/科研域名、拦截商业站点）
    c_clients, c_reqs = [], []
    sx_payload = json.dumps({
        'results': [
            {'url': 'https://example.com/a', 'title': '商业网站拦截'},
            {'url': 'https://www.tsinghua.edu.cn/b.html', 'title': '高校科研政策放行'},
            {'url': 'https://www.gov.cn/zhengce/202612/demo.html', 'title': '国务院官方政策'},
        ]
    }).encode('utf-8')
    monkeypatch.setenv('DISCOVERY_SEARCH_ENDPOINT', 'http://searxng:8080/search')
    sx_links, sx_err = fetch_search_proxy_results(
        '高新技术企业',
        http_client_factory=lambda **kw: _AdapterHttpClient(
            lambda _m, _u, **_k: _AdapterResp(200, {'content-type': 'application/json'}, sx_payload),
            c_clients,
            c_reqs,
            **kw,
        ),
    )
    assert sx_err is None
    assert [x['url'] for x in sx_links] == [
        'https://www.tsinghua.edu.cn/b.html',
        'https://www.gov.cn/zhengce/202612/demo.html',
    ]
    assert c_clients[-1]['trust_env'] is False and c_clients[-1]['follow_redirects'] is False
    assert 'site:gov.cn' not in c_reqs[-1]['params']['q']

    # 3. Bocha 商业适配器（仅服务端 Key + Bearer + 拦截公众号）
    monkeypatch.setenv('DISCOVERY_SEARCH_PROVIDER', 'bocha')
    monkeypatch.delenv('DISCOVERY_SEARCH_ENDPOINT', raising=False)
    monkeypatch.setenv('DISCOVERY_SEARCH_API_KEY', 'sk-bocha-secret-999')
    bocha_payload = json.dumps({
        'data': {
            'webPages': {
                'value': [
                    {'url': 'https://mp.weixin.qq.com/s/1', 'name': '公众号拦截'},
                    {'url': 'https://kw.beijing.gov.cn/art1.html', 'name': '北京科委通知'},
                ]
            }
        }
    }).encode('utf-8')
    c_clients.clear()
    c_reqs.clear()
    b_links, b_err = fetch_search_proxy_results(
        '北京 研发 补贴',
        http_client_factory=lambda **kw: _AdapterHttpClient(
            lambda _m, _u, **_k: _AdapterResp(200, {'content-type': 'application/json'}, bocha_payload),
            c_clients,
            c_reqs,
            **kw,
        ),
    )
    assert b_err is None
    assert [x['url'] for x in b_links] == ['https://kw.beijing.gov.cn/art1.html']
    assert c_clients[-1]['headers']['Authorization'] == 'Bearer sk-bocha-secret-999'
    assert c_reqs[-1]['url'] == 'https://api.bochaai.com/v1/web-search'
    assert c_reqs[-1]['json']['query'] == '北京 研发 补贴'

    # 4. Zhipu 商业适配器（显式 search_engine=search_std + search_query <= 70 截断 + 放行 .org.cn/.gov.cn 拦商业域名）
    monkeypatch.setenv('DISCOVERY_SEARCH_PROVIDER', 'zhipu')
    monkeypatch.setenv('DISCOVERY_SEARCH_API_KEY', 'sk-zhipu-secret-888')
    zhipu_payload = json.dumps({
        'search_result': [
            {'link': 'https://example.com/fake', 'title': '商业域名拦截'},
            {'link': 'https://www.csc.org.cn/notice.html', 'title': '学会官网放行'},
            {'link': 'https://kjt.ln.gov.cn/zhipu1.html', 'title': '辽宁科技厅通知'},
        ]
    }).encode('utf-8')
    c_reqs.clear()
    long_query = '北京市与辽宁省关于推进软件和信息技术服务业及网络安全产业高质量发展财政资金补贴办法实施细则申报指南通知全文'
    z_links, z_err = fetch_search_proxy_results(
        long_query,
        http_client_factory=lambda **kw: _AdapterHttpClient(
            lambda _m, _u, **_k: _AdapterResp(200, {'content-type': 'application/json'}, zhipu_payload),
            c_clients,
            c_reqs,
            **kw,
        ),
    )
    assert z_err is None
    assert [x['url'] for x in z_links] == [
        'https://www.csc.org.cn/notice.html',
        'https://kjt.ln.gov.cn/zhipu1.html',
    ]
    sent_json = c_reqs[-1]['json']
    assert sent_json['search_engine'] == 'search_std'
    assert len(sent_json['search_query']) <= 70
    assert 'site:gov.cn' not in sent_json['search_query']

    # 5. Qianfan 商业适配器 + 异常不泄露 API Key
    monkeypatch.setenv('DISCOVERY_SEARCH_PROVIDER', 'qianfan')
    monkeypatch.setenv('DISCOVERY_SEARCH_API_KEY', 'sk-qianfan-topsecret-777')
    qf_payload = json.dumps({
        'references': [
            {'url': 'https://gxj.shenyang.gov.cn/qf1.html', 'title': '沈阳工信局通知'},
            {'url': 'https://chacewang.com/ad', 'title': '商业站拦截'},
        ]
    }).encode('utf-8')
    c_reqs.clear()
    q_links, q_err = fetch_search_proxy_results(
        '沈阳 专精特新',
        http_client_factory=lambda **kw: _AdapterHttpClient(
            lambda _m, _u, **_k: _AdapterResp(200, {'content-type': 'application/json'}, qf_payload),
            c_clients,
            c_reqs,
            **kw,
        ),
    )
    assert q_err is None
    assert [x['url'] for x in q_links] == ['https://gxj.shenyang.gov.cn/qf1.html']
    assert c_reqs[-1]['url'] == 'https://qianfan.baidubce.com/v2/ai_search/web_search'

    # HTTP 500 错误不得泄露密钥
    err_links, err_msg = fetch_search_proxy_results(
        '测试错误',
        http_client_factory=lambda **kw: _AdapterHttpClient(
            lambda _m, _u, **_k: _AdapterResp(500, {}, b'sk-qianfan-topsecret-777 error'),
            c_clients,
            c_reqs,
            **kw,
        ),
    )
    assert err_links == [] and 'sk-qianfan-topsecret-777' not in (err_msg or '')


def test_core_dictionary_detail_api_and_notification_link_path(
    client,
    session_factory,
    reader_token,
    admin_token,
    auth_headers,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('PI_STORAGE_ROOT', str(tmp_path / 'storage'))
    with session_factory() as session:
        session.add(m.Region(region_code='110000', region_name='北京市', level='provincial', parent_code='000000'))
        session.add(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', aliases='软件,信息安全', is_selectable=True))
        session.add(m.Industry(industry_code='HIDDEN', industry_name='不可选分类', is_selectable=False))
        now = m._utc_now()
        session.add(m.PolicySource(
            source_id='DICT-SRC-1',
            source_name='北京市科委测试',
            source_url='https://kw.beijing.gov.cn/',
            status='active',
            created_at=now,
            updated_at=now,
        ))
        session.commit()

        imp = import_manual_policy(
            session,
            raw_bytes=b'<html><body>' + ('第一条 支持北京市高新技术企业申请研发补贴与专精特新培育。' * 4).encode('utf-8') + b'</body></html>',
            ext='.html',
            title='北京高企资助测试政策',
            source_id='DICT-SRC-1',
            region_code='110000',
            policy_type='研发创新',
            industry_codes=['I65'],
            actor={'sub': 'admin', 'role': 'admin'},
        )
        session.add(m.ApplicationWindow(
            window_id='WIN-TEST-1',
            policy_id=imp['policy']['policy_id'],
            batch_no='2027年第一批',
            open_at=date(2027, 1, 10),
            close_at=date(2027, 5, 31),
        ))
        session.commit()

    # 1. 未登录 401；普通登录后可读 4 类核心字典明细；非法 kind 返回 422 invalid_core_dictionary_kind
    assert client.get('/api/dictionaries/core/regions').status_code == 401

    r_reg = client.get('/api/dictionaries/core/regions', headers=auth_headers(reader_token))
    assert r_reg.status_code == 200
    assert r_reg.json()['items'][0]['code'] == '110000'

    r_ind = client.get('/api/dictionaries/core/industries', headers=auth_headers(reader_token))
    assert r_ind.status_code == 200
    ind_codes = [x['code'] for x in r_ind.json()['items']]
    assert ind_codes == ['I65']

    r_pt = client.get('/api/dictionaries/core/policy_types', headers=auth_headers(reader_token))
    assert r_pt.status_code == 200
    pt_map = {x['code']: x['policy_count'] for x in r_pt.json()['items']}
    assert pt_map['研发创新'] == 1

    r_win = client.get('/api/dictionaries/core/application_windows', headers=auth_headers(admin_token))
    assert r_win.status_code == 200
    assert r_win.json()['total'] == 1
    assert r_win.json()['items'][0]['policy_title'] == '北京高企资助测试政策'
    assert r_win.json()['items'][0]['batch_no'] == '2027年第一批'

    r_bad = client.get('/api/dictionaries/core/unknown_kind', headers=auth_headers(reader_token))
    assert r_bad.status_code == 422
    assert r_bad.json()['detail']['code'] == 'invalid_core_dictionary_kind'

    # 2. 巡检发现新候选时，管理员站内通知 link_path 指向 /admin/discovery
    list_html = '<html><body><a href="/zc/n1.html">2027年新政策测试标题不少于十个字</a></body></html>'.encode('utf-8')
    detail_html = (
        '<html><head><title>2027年北京市软件研发支持政策</title></head><body>'
        '<h1>2027年北京市软件研发支持政策</h1>'
        '<p>第一条 面向北京市软件与信息安全企业提供项目资金资助，申报截止日期为 2027-08-31。'
        + ('企业须依法注册并满足相关研发经费占比条件后申报。' * 6)
        + '</p></body></html>'
    ).encode('utf-8')
    p_routes = {
        'https://kw.beijing.gov.cn/list.html': _AdapterResp(200, {'content-type': 'text/html; charset=utf-8'}, list_html),
        'https://kw.beijing.gov.cn/zc/n1.html': _AdapterResp(200, {'content-type': 'text/html; charset=utf-8'}, detail_html),
    }
    with session_factory() as session:
        run_channel_patrol(
            session,
            channels_override=[{
                'channel_id': 'NOTIF-BJ',
                'source_id': 'DICT-SRC-1',
                'source_name': '北京市科委测试',
                'publisher': '北京市科委',
                'level': 'provincial',
                'region_code': '110000',
                'region_name': '北京市',
                'list_url': 'https://kw.beijing.gov.cn/list.html',
                'default_policy_type': '研发创新',
                'link_pattern': r'/zc/',
                'enabled': True,
            }],
            resolver=lambda _h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _AdapterHttpClient(lambda _m, u, **_k: p_routes[u], [], [], **kw),
        )
        session.commit()
        notif = session.query(m.UserNotification).order_by(m.UserNotification.id.desc()).first()
        assert notif is not None
        assert notif.link_path == '/admin/discovery'


def test_frontend_nav_slimming_settings_redirects_and_handout_layout_sources() -> None:
    app_vue = ROOT / 'frontend/src/App.vue'
    if app_vue.is_file():
        app_txt = app_vue.read_text(encoding='utf-8')
        assert 'sidebar-footer' not in app_txt
        for route_path in ('/admin/discovery', '/admin/usage', '/admin/audit', '/admin/settings'):
            assert route_path in app_txt

    router_ts = ROOT / 'frontend/src/router/index.ts'
    if router_ts.is_file():
        r_txt = router_ts.read_text(encoding='utf-8')
        for route_path in ('/admin/discovery', '/admin/usage', '/admin/audit'):
            assert route_path in r_txt

    settings_vue = ROOT / 'frontend/src/views/AdminSettingsView.vue'
    if settings_vue.is_file():
        s_txt = settings_vue.read_text(encoding='utf-8')
        assert "['users', 'branding', 'model', 'dictionaries']" in s_txt
        assert '/admin/discovery' in s_txt and '/admin/usage' in s_txt and '/admin/audit' in s_txt

    handout_vue = ROOT / 'frontend/src/views/HandoutView.vue'
    if handout_vue.is_file():
        h_txt = handout_vue.read_text(encoding='utf-8')
        assert 'dedupedCitations' in h_txt
        assert 'rgba(15, 23, 42, 0.035)' in h_txt
        assert 'top: 108px;' in h_txt
        assert 'grid-template-columns: repeat(3, minmax(0, 1fr))' in h_txt

    dict_vue = ROOT / 'frontend/src/components/DictionaryPanel.vue'
    if dict_vue.is_file():
        d_txt = dict_vue.read_text(encoding='utf-8')
        assert 'coreDetail' in d_txt
