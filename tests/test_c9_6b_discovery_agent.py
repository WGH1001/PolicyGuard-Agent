# -*- coding: utf-8 -*-
"""C9.6b · AI 政策发现 Agent、站内/搜索扩展口、轻量定时巡检与 C9.6a 底座热修（100% 离线测试）。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend import models as m
from backend.services.policy import import_manual_policy
from backend.services.policy_discovery import (
    cleanup_stale_discovery_cache,
    fetch_single_url_preview,
    ignore_candidate,
    import_url_candidate,
    run_channel_patrol,
    run_scheduled_patrol,
)
from backend.services.policy_discovery_agent import (
    fetch_search_proxy_results,
    run_ai_policy_discovery,
    run_site_search_tool,
)
from core.llm_gateway import LLMResponse
from core.policy_fetcher import detect_anti_bot_or_empty, fetch_and_extract_policy
from core.source_guard import safe_fetch_url


class _StreamResp:
    def __init__(self, status_code: int, headers: dict, chunks: list[bytes]):
        self.status_code = status_code
        self.headers = headers
        self._chunks = chunks
        self.content = b''.join(chunks)
        self.read_chunks = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def iter_bytes(self):
        for c in self._chunks:
            self.read_chunks += 1
            yield c


class _StreamHttpClient:
    def __init__(self, handler, recorded_kwargs: list[dict] | None = None, **kwargs):
        if recorded_kwargs is not None:
            recorded_kwargs.append(dict(kwargs))
        self._handler = handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def stream(self, method: str, url: str, **kwargs):
        return self._handler(method, url, **kwargs)


class _SimpleGetClient:
    def __init__(self, handler, recorded_kwargs: list[dict] | None = None, **kwargs):
        if recorded_kwargs is not None:
            recorded_kwargs.append(dict(kwargs))
        self._handler = handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def get(self, url: str, **kwargs):
        return self._handler('GET', url, **kwargs)


class _MockLlmClient:
    def __init__(self, replies: list[str], usage_prompt: int = 120, usage_comp: int = 60):
        self.replies = list(replies)
        self.calls: list[dict] = []
        self._hook = None
        self.usage_prompt = usage_prompt
        self.usage_comp = usage_comp

    def set_usage_hook(self, cb):
        self._hook = cb

    def chat(self, messages, *, model_tier='flash', reasoning_effort=None, temperature=0.1):
        self.calls.append({
            'messages': messages,
            'model_tier': model_tier,
            'reasoning_effort': reasoning_effort,
            'temperature': temperature,
        })
        text = self.replies.pop(0) if self.replies else '{}'
        if self._hook is not None:
            self._hook({
                'model_name': 'glm-5-flash',
                'call_type': 'chat',
                'prompt_tokens': self.usage_prompt,
                'completion_tokens': self.usage_comp,
                'total_tokens': self.usage_prompt + self.usage_comp,
                'estimated_cost': None,
                'currency': 'CNY',
                'pricing_matched': False,
                'usage_estimated': False,
            })
        return LLMResponse(
            content=text,
            model='glm-5-flash',
            prompt_tokens=self.usage_prompt,
            completion_tokens=self.usage_comp,
        )


def _seed_base_dicts(session_factory) -> None:
    with session_factory() as session:
        for code, name, level, parent in (
            ('000000', '全国', 'national', None),
            ('110000', '北京市', 'provincial', '000000'),
            ('210000', '辽宁省', 'provincial', '000000'),
            ('210100', '沈阳市', 'municipal', '210000'),
        ):
            if session.get(m.Region, code) is None:
                session.add(m.Region(region_code=code, region_name=name, level=level, parent_code=parent))
        if session.get(m.Industry, 'I65') is None:
            session.add(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', is_selectable=True))
        if session.get(m.PolicySource, 'TEST-SRC-BJ') is None:
            now = m._utc_now()
            session.add(m.PolicySource(
                source_id='TEST-SRC-BJ',
                source_name='北京市科委测试来源',
                source_type='官方门户',
                publisher='北京市科委',
                source_url='https://kw.beijing.gov.cn/',
                status='active',
                origin='manual',
                created_at=now,
                updated_at=now,
            ))
        session.commit()


def test_c9_6a_hotfix_stream_truncation_mime_and_long_text_antibot() -> None:
    resolver = lambda h: ['114.114.114.114']
    tracked_resp: list[_StreamResp] = []

    def handler(_method: str, url: str, **_kw):
        if url.endswith('/big.html'):
            resp = _StreamResp(
                200,
                {'content-type': 'text/html; charset=utf-8'},
                [b'A' * 600, b'B' * 600, b'C' * 600, b'D' * 600],
            )
            tracked_resp.append(resp)
            return resp
        if url.endswith('/banner.png'):
            return _StreamResp(200, {'content-type': 'image/png'}, [b'\x89PNG\r\n'])
        if url.endswith('/pack.zip'):
            return _StreamResp(200, {'content-type': 'application/zip'}, [b'PK\x03\x04'])
        if url.endswith('/blob'):
            return _StreamResp(200, {'content-type': 'application/octet-stream'}, [b'\x00\x01\x02'])
        if url.endswith('/notice.pdf'):
            return _StreamResp(200, {'content-type': 'application/octet-stream'}, [b'%PDF-1.4\nhello'])
        if url.endswith('/long_gov.html'):
            long_body = (
                '<html><head><title>北京市申报系统实名登录与申报指南</title></head><body>'
                '<h1>北京市申报系统实名登录与申报指南</h1>'
                '<p>第一条 申报单位首次登录请先完成法人注册并接收短信验证码完成实名核验；'
                '若浏览器拦截弹窗，请开启JavaScript并允许本地窗口提示后继续填报材料。'
                + ('本条款适用于在北京市注册且研发投入占比符合高新技术企业认定条件的软件企业。' * 15)
                + '</p></body></html>'
            ).encode('utf-8')
            return _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, [long_body])
        return _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, ['<html><body>请开启JavaScript完成验证码</body></html>'.encode('utf-8')])

    factory = lambda **kw: _StreamHttpClient(handler, **kw)

    # 1. 流式累计超 max_bytes 立即中断，绝不读完整响应
    res_big = safe_fetch_url('https://kw.beijing.gov.cn/big.html', max_bytes=1024, resolver=resolver, http_client_factory=factory)
    assert res_big['ok'] is False
    assert res_big['status'] == 'too_large'
    assert tracked_resp[0].read_chunks == 2

    # 2. 非文档 MIME 显式拦截 unsupported_mime；带 .pdf 后缀的 octet-stream 放行
    for bad_u in (
        'https://kw.beijing.gov.cn/banner.png',
        'https://kw.beijing.gov.cn/pack.zip',
        'https://kw.beijing.gov.cn/blob',
    ):
        bad_r = safe_fetch_url(bad_u, resolver=resolver, http_client_factory=factory)
        assert bad_r['ok'] is False
        assert bad_r['status'] == 'unsupported_mime'

    ok_pdf = safe_fetch_url('https://kw.beijing.gov.cn/notice.pdf', resolver=resolver, http_client_factory=factory)
    assert ok_pdf['ok'] is True
    assert ok_pdf['ext'] == '.pdf'

    # 3. 长篇正常政务通知含"验证码"/"请开启JavaScript"不被误杀；<300字短反爬页准确拦截
    res_long = fetch_and_extract_policy('https://kw.beijing.gov.cn/long_gov.html', resolver=resolver, http_client_factory=factory)
    assert res_long['ok'] is True
    assert len(res_long['extracted_preview']) <= 1500
    assert detect_anti_bot_or_empty(b'x', '请先输入验证码完成访问，当前文本很短。', '.html', 200)[0] == 'anti_bot'


def test_c9_6a_hotfix_deferred_delete_region_sync_utc_and_skip_ignored(
    session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_dicts(session_factory)
    storage_dir = tmp_path / 'storage'
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage_dir))

    html_v1 = (
        '<html><head><title>2027年北京市软件企业研发资助办法</title></head><body>'
        '<h1>2027年北京市软件企业研发资助办法</h1>'
        '<p>京科发〔2026〕51号。第一条 在北京市注册的软件和信息技术服务业企业，'
        '研发费用总额占同期销售收入总额比例不低于5%的，可申请最高300万元项目资助。'
        + ('企业须依法纳税并保持良好信用记录，符合高新技术企业申报支持条件。' * 8)
        + '</p></body></html>'
    ).encode('utf-8')
    html_v2 = (
        '<html><head><title>2027年北京市软件企业研发资助办法（修订版）</title></head><body>'
        '<h1>2027年北京市软件企业研发资助办法（修订版）</h1>'
        '<p>京科发〔2026〕52号。第一条 在北京市注册且拥有核心知识产权的软件企业，'
        '可按规定申报研发经费后补助支持，最高资助额度350万元人民币。'
        + ('具体申报材料要求与时间安排详见当年北京市科委正式申报指南通知正文。' * 8)
        + '</p></body></html>'
    ).encode('utf-8')
    routes = {
        'https://kw.beijing.gov.cn/p_commit.html': _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, [html_v1]),
        'https://kw.beijing.gov.cn/p_rollback.html': _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, [html_v2]),
    }
    factory = lambda **kw: _StreamHttpClient(lambda _m, u, **_k: routes[u], **kw)
    resolver = lambda h: ['114.114.114.114']

    # 1. 同 URL 重复 pending 预览复用，不残留多余缓存文件；rollback 后缓存保留，commit 后物理删除；region_name 同步
    with session_factory() as session:
        p1 = fetch_single_url_preview(
            session,
            url='https://kw.beijing.gov.cn/p_commit.html',
            region_code='000000',
            policy_type='研发创新',
            resolver=resolver,
            http_client_factory=factory,
        )
        session.commit()
        cid1 = p1['candidate_id']

        p1_again = fetch_single_url_preview(
            session,
            url='https://kw.beijing.gov.cn/p_commit.html',
            region_code='000000',
            policy_type='研发创新',
            resolver=resolver,
            http_client_factory=factory,
        )
        session.commit()
        assert p1_again['candidate_id'] == cid1

        p2 = fetch_single_url_preview(
            session,
            url='https://kw.beijing.gov.cn/p_rollback.html',
            region_code='000000',
            policy_type='研发创新',
            resolver=resolver,
            http_client_factory=factory,
        )
        session.commit()
        cid2 = p2['candidate_id']
        cache_file2 = list((storage_dir / 'discovery_cache').glob(f'{cid2}*'))[0]

        # ignore 后未 commit 先 rollback -> 缓存文件必须在磁盘保留
        ignore_candidate(session, candidate_id=cid2, status='ignored', actor={'sub': 'admin', 'role': 'admin'})
        assert cache_file2.is_file()
        session.rollback()
        assert cache_file2.is_file()

        # 入库微调 region_code='110000' -> commit 前文件仍在，commit 后删除且 region_name 同步为 '北京市'
        cache_file1 = list((storage_dir / 'discovery_cache').glob(f'{cid1}*'))[0]
        import_url_candidate(
            session,
            candidate_id=cid1,
            overrides={
                'title': '2027年北京市软件企业研发资助办法',
                'region_code': '110000',
                'policy_type': '研发创新',
                'industry_codes': ['I65'],
            },
            actor={'sub': 'admin', 'role': 'admin'},
        )
        assert cache_file1.is_file()
        session.commit()
        assert not cache_file1.is_file()
        cand1_row = session.query(m.PolicyDiscoveryCandidate).filter_by(candidate_id=cid1).first()
        assert cand1_row.region_name == '北京市'

        # 2. UTC 时区修复：超过 7d+1h 的孤立文件应清理，距离 7d 还差 1h 的不应误删
        now_utc = datetime.now(timezone.utc)
        fresh_file = storage_dir / 'discovery_cache' / 'orphan_within_7d.html'
        old_file = storage_dir / 'discovery_cache' / 'orphan_expired.html'
        fresh_file.write_text('keep', encoding='utf-8')
        old_file.write_text('drop', encoding='utf-8')
        ts_keep = (now_utc - timedelta(days=7) + timedelta(hours=1)).timestamp()
        ts_drop = (now_utc - timedelta(days=7) - timedelta(hours=1)).timestamp()
        os.utime(fresh_file, (ts_keep, ts_keep))
        os.utime(old_file, (ts_drop, ts_drop))
        removed = cleanup_stale_discovery_cache(session, days=7)
        session.commit()
        assert removed >= 1
        assert fresh_file.is_file()
        assert not old_file.is_file()

        # 3. run_channel_patrol 跳过已 ignored 的 URL 与 PolicyFile.source_url
        import_manual_policy(
            session,
            raw_bytes=b'<html><body>' + ('已登记文件来源政策的完整正文条款内容不少于二十字验证通过。' * 4).encode('utf-8') + b'</body></html>',
            ext='.html',
            title='已有文件URL政策',
            source_id='TEST-SRC-BJ',
            region_code='110000',
            policy_type='研发创新',
            source_url='https://kw.beijing.gov.cn/from_file.html',
            actor={'sub': 'admin', 'role': 'admin'},
        )
        ignore_candidate(session, candidate_id=cid2, status='ignored', actor={'sub': 'admin', 'role': 'admin'})
        session.commit()

        detail_calls: list[str] = []
        list_html = (
            '<html><body>'
            '<a href="/p_rollback.html">已忽略的旧政策链接</a>'
            '<a href="/from_file.html">文件表已有的政策链接</a>'
            '</body></html>'
        ).encode('utf-8')

        def patrol_handler(_m: str, u: str, **_k):
            detail_calls.append(u)
            if u == 'https://kw.beijing.gov.cn/list.html':
                return _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, [list_html])
            raise AssertionError(f'should skip already ignored/file-owned url: {u}')

        patrol_res = run_channel_patrol(
            session,
            channels_override=[{
                'channel_id': 'MOCK-BJ',
                'source_id': 'TEST-SRC-BJ',
                'source_name': '北京科委测试',
                'publisher': '北京市科委',
                'region_code': '110000',
                'region_name': '北京市',
                'level': 'provincial',
                'default_policy_type': '研发创新',
                'list_url': 'https://kw.beijing.gov.cn/list.html',
                'link_pattern': r'\.html',
                'enabled': True,
            }],
            resolver=resolver,
            http_client_factory=lambda **kw: _StreamHttpClient(patrol_handler, **kw),
        )
        session.commit()
        assert detail_calls == ['https://kw.beijing.gov.cn/list.html']
        assert patrol_res['run']['duplicate_count'] == 2
        assert patrol_res['run']['fetched_count'] == 0


def test_ai_policy_discovery_agent_tools_dedup_before_step4_and_usage_billing(
    client,
    session_factory,
    admin_token,
    reader_token,
    reviewer_token,
    auth_headers,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_dicts(session_factory)
    storage_dir = tmp_path / 'storage'
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage_dir))

    # 1. 非管理员 403 / 未登录 401
    assert client.post('/api/sources/discovery/ai-search', json={'query': '北京软件补贴'}).status_code == 401
    assert client.post('/api/sources/discovery/ai-search', json={'query': '北京软件补贴'}, headers=auth_headers(reader_token)).status_code == 403
    assert client.post('/api/sources/discovery/ai-search', json={'query': '北京软件补贴'}, headers=auth_headers(reviewer_token)).status_code == 403

    # 2. 缺 PRIVATE_API_KEY -> 显式 503 且零用量写入
    monkeypatch.delenv('PRIVATE_API_KEY', raising=False)
    r_503 = client.post('/api/sources/discovery/ai-search', json={'query': '北京软件补贴'}, headers=auth_headers(admin_token))
    assert r_503.status_code == 503
    with session_factory() as session:
        assert session.query(m.LlmUsageLog).count() == 0

    # 3. 工具 B（{query} quote_plus 编码）+ 工具 C（DISCOVERY_SEARCH_ENDPOINT 内网 IP 不走 check_host_dns、统一放行官方/科研受控域名并拦截商业域名）
    proxy_recorded: list[dict] = []
    proxy_urls: list[str] = []
    searx_payload = json.dumps({
        'results': [
            {'url': 'https://example.com/fake-commercial', 'title': '商业网站假政策'},
            {'url': 'https://mp.weixin.qq.com/s/fake-wechat', 'title': '公众号拦截'},
            {'url': 'https://www.tsinghua.edu.cn/notice.html', 'title': '高校科研政策放行'},
            {'url': 'https://www.cas.ac.cn/fund.html', 'title': '科研院所基金放行'},
            {'url': 'https://kw.beijing.gov.cn/proxy_ok.html', 'title': '北京市软件和信息安全专项资金通知'},
        ]
    }).encode('utf-8')

    def proxy_handler(_m: str, url: str, params=None, **_kw):
        proxy_urls.append(url if not params else f'{url}?q={params.get("q")}')
        return _StreamResp(200, {'content-type': 'application/json'}, [searx_payload])

    monkeypatch.setenv('DISCOVERY_SEARCH_ENDPOINT', 'http://10.99.0.8:8080/search')
    # 确保 check_host_dns 就算遇到内网 SearXNG IP 也不会阻断代理（因为根本不调 check_host_dns）
    c_links, c_err = fetch_search_proxy_results(
        '北京 软件 补贴',
        http_client_factory=lambda **kw: _SimpleGetClient(proxy_handler, proxy_recorded, **kw),
    )
    assert c_err is None
    assert [x['url'] for x in c_links] == [
        'https://www.tsinghua.edu.cn/notice.html',
        'https://www.cas.ac.cn/fund.html',
        'https://kw.beijing.gov.cn/proxy_ok.html',
    ]
    assert proxy_recorded and proxy_recorded[0]['trust_env'] is False and proxy_recorded[0]['follow_redirects'] is False

    # 工具 B 站内搜索模板与 HTML/JSON 返回测试
    site_search_seen: list[str] = []
    site_json = json.dumps({
        'results': [
            {'url': 'https://chacewang.com/noise', 'title': '商业噪声'},
            {'url': 'https://kw.beijing.gov.cn/site_hit.html', 'title': '站内命中政策'},
        ]
    }).encode('utf-8')

    def site_handler(_m: str, u: str, **_k):
        site_search_seen.append(u)
        return _StreamResp(200, {'content-type': 'application/json'}, [site_json])

    b_links, b_err = run_site_search_tool(
        {'site_search_url': 'https://kw.beijing.gov.cn/s?kw={query}', 'region_code': '110000'},
        '高企 研发',
        resolver=lambda h: ['114.114.114.114'],
        http_client_factory=lambda **kw: _StreamHttpClient(site_handler, **kw),
    )
    assert b_err is None
    assert '%E9%AB%98%E4%BC%81+%E7%A0%94%E5%8F%91' in site_search_seen[0]
    assert [x['url'] for x in b_links] == ['https://kw.beijing.gov.cn/site_hit.html']

    # 4. 完整 4 步 AI 发现：栏目 + 工具 C 代理，含全新条目 -> 调 Step 1 + Step 4 且带 actor.tenant_id 记入 policy_discovery
    list_html = (
        '<html><body>'
        '<a href="/zc/bj_ai_new.html">关于开展2027年北京市软件产业专项支持申报的通知</a>'
        '<a href="https://commercial-fake.com/bad.html">外部假链接</a>'
        '</body></html>'
    ).encode('utf-8')
    detail_new = (
        '<html><head><title>关于开展2027年北京市软件产业专项支持申报的通知</title></head><body>'
        '<h1>关于开展2027年北京市软件产业专项支持申报的通知</h1>'
        '<p>发文机关：北京市科委 京科发〔2026〕77号 发布日期：2026-12-10</p>'
        '<p>第一条 重点支持北京市注册的软件和信息技术服务业高新技术企业开展核心攻关，最高补贴500万元。'
        + ('申报截止：2027-09-30。请相关单位按要求在官网提交材料核对条件。' * 5)
        + '</p></body></html>'
    ).encode('utf-8')

    agent_proxy_payload = json.dumps({
        'results': [
            {'url': 'https://example.com/fake-commercial', 'title': '商业网站假政策'},
            {'url': 'https://kw.beijing.gov.cn/proxy_ok.html', 'title': '北京市软件和信息安全专项资金通知'},
        ]
    }).encode('utf-8')

    def agent_proxy_handler(_m: str, url: str, params=None, **_kw):
        return _StreamResp(200, {'content-type': 'application/json'}, [agent_proxy_payload])

    agent_routes = {
        'https://kw.beijing.gov.cn/list.html': _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, [list_html]),
        'https://kw.beijing.gov.cn/zc/bj_ai_new.html': _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, [detail_new]),
        'https://kw.beijing.gov.cn/proxy_ok.html': _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, [detail_new]),  # 同正文用于测 Step 3 立即 SHA 查重！
    }
    mock_channels = [{
        'channel_id': 'AI-TEST-BJ',
        'source_id': 'DISC-SRC-AI-BJ',
        'source_name': '北京科委AI测试栏目',
        'publisher': '北京市科委',
        'level': 'provincial',
        'region_code': '110000',
        'region_name': '北京市',
        'list_url': 'https://kw.beijing.gov.cn/list.html',
        'default_policy_type': '研发创新',
        'link_pattern': r'/zc/',
        'site_search_url': None,
        'enabled': True,
    }]
    monkeypatch.setattr('backend.services.policy_discovery_agent.load_discovery_channels', lambda: mock_channels)

    llm_ok = _MockLlmClient([
        json.dumps({
            'region_codes': ['110000'],
            'keywords': ['软件', '补贴'],
            'policy_types': ['研发创新'],
            'search_queries': ['北京 软件 研发 补贴'],
        }),
        json.dumps({
            'title': '2027年北京市软件产业专项支持申报通知',
            'issuer': '北京市科学技术委员会',
            'document_no': '京科发〔2026〕77号',
            'region_code': '110000',
            'policy_type': '研发创新',
            'published_at': '2026-12-10',
            'deadline': '2027-09-30',
        }),
    ])

    admin_user_id = 1
    with session_factory() as session:
        adm = session.query(m.User).filter_by(username='admin').first()
        admin_user_id = adm.id
        admin_tid = adm.tenant_id

        res1 = run_ai_policy_discovery(
            session,
            query='找一下北京市软件和网络安全研发补贴政策',
            max_candidates=5,
            actor={'sub': 'admin', 'role': 'admin', 'uid': admin_user_id, 'tenant_id': admin_tid},
            llm_client=llm_ok,
            resolver=lambda h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _StreamHttpClient(lambda _m, u, **_k: agent_routes[u], **kw),
            proxy_http_client_factory=lambda **kw: _SimpleGetClient(agent_proxy_handler, **kw),
        )
        session.commit()

        assert res1['skipped_llm_extract'] is False
        assert res1['truncated'] is False
        assert res1['run']['new_candidates_count'] == 1
        assert res1['run']['duplicate_count'] == 1
        assert res1['candidates'][0]['discovery_mode'] == 'ai_discovery'
        assert all(c['reasoning_effort'] == 'low' for c in llm_ok.calls)
        assert len(llm_ok.calls) == 2

        usage_rows = session.query(m.LlmUsageLog).filter_by(module='policy_discovery').all()
        assert len(usage_rows) == 2
        assert all(row.tenant_id == admin_tid and row.user_id == admin_user_id for row in usage_rows)

        # 5. 第二次执行完全重复：Step 3 全部命中跳过，彻底跳过 Step 4（仅调用 1 次 Step 1 规划）
        llm_dup = _MockLlmClient([
            json.dumps({
                'region_codes': ['110000'],
                'keywords': ['软件', '补贴'],
                'policy_types': ['研发创新'],
                'search_queries': ['北京 软件 研发 补贴'],
            }),
            json.dumps({'title': 'SHOULD_NOT_CALL_STEP4'}),
        ])
        res2 = run_ai_policy_discovery(
            session,
            query='再次查北京市软件研发补贴',
            max_candidates=5,
            clear_previous_pending=False,
            actor={'sub': 'admin', 'role': 'admin', 'uid': admin_user_id, 'tenant_id': admin_tid},
            llm_client=llm_dup,
            resolver=lambda h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _StreamHttpClient(lambda _m, u, **_k: agent_routes[u], **kw),
            proxy_http_client_factory=lambda **kw: _SimpleGetClient(agent_proxy_handler, **kw),
        )
        session.commit()
        assert res2['skipped_llm_extract'] is True
        assert res2['run']['new_candidates_count'] == 0
        assert len(llm_dup.calls) == 1

        # 6. 时间预算超限触发截断（budget_seconds=0.05 与递增 time_fn）
        ticks = iter([0.0, 0.01, 100.0, 100.0])
        llm_budget = _MockLlmClient([json.dumps({'region_codes': ['110000'], 'keywords': ['软件']})])
        res3 = run_ai_policy_discovery(
            session,
            query='预算截断验证',
            actor={'sub': 'admin', 'role': 'admin', 'uid': admin_user_id, 'tenant_id': admin_tid},
            llm_client=llm_budget,
            resolver=lambda h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _StreamHttpClient(lambda _m, u, **_k: agent_routes[u], **kw),
            proxy_http_client_factory=lambda **kw: _SimpleGetClient(agent_proxy_handler, **kw),
            budget_seconds=0.05,
            time_fn=lambda: next(ticks, 100.0),
        )
        session.commit()
        assert res3['truncated'] is True
        assert any(a.get('status') == 'budget_exceeded' for a in res3['run']['alerts'])


def test_scheduled_patrol_reentrancy_and_nonblocking_lifespan(
    session_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_base_dicts(session_factory)
    monkeypatch.delenv('REDIS_URL', raising=False)
    monkeypatch.setattr(
        'backend.services.policy_discovery.load_discovery_channels',
        lambda: [{
            'channel_id': 'SCHED-BJ',
            'source_id': 'TEST-SRC-BJ',
            'source_name': '北京定时巡检测试',
            'publisher': '北京市科委',
            'level': 'provincial',
            'region_code': '110000',
            'region_name': '北京市',
            'list_url': 'https://kw.beijing.gov.cn/sched.html',
            'default_policy_type': '研发创新',
            'link_pattern': r'\.html',
            'enabled': True,
        }],
    )
    list_html = b'<html><body><a href="/sched.html">noop</a></body></html>'
    factory = lambda **kw: _StreamHttpClient(
        lambda _m, _u, **_k: _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, [list_html]),
        **kw,
    )
    resolver = lambda h: ['114.114.114.114']

    # 1. 首次定时巡检成功落库；间隔周期内第二次调用直接防重入跳过
    first = run_scheduled_patrol(session_factory, interval_hours=24, resolver=resolver, http_client_factory=factory)
    assert first['skipped'] is False
    assert first['run']['run_type'] == 'scheduled_patrol'

    second = run_scheduled_patrol(session_factory, interval_hours=24, resolver=resolver, http_client_factory=factory)
    assert second['skipped'] is True
    assert second['reason'] == 'within_interval'

    # 2. 若存在 running 中的 scheduled_patrol 记录也应跳过
    with session_factory() as session:
        session.add(m.PolicyDiscoveryRun(
            run_id='DRUN-RUNNING-GUARD',
            run_type='scheduled_patrol',
            status='running',
            triggered_by='scheduler',
            started_at=m._utc_now(),
        ))
        session.commit()

    third = run_scheduled_patrol(session_factory, interval_hours=24, resolver=resolver, http_client_factory=factory)
    assert third['skipped'] is True
    assert third['reason'] == 'already_running'

    # 3. 开启 DISCOVERY_SCHEDULE_ENABLED=1 时，lifespan 启动不阻塞同步巡检且优雅退出
    monkeypatch.setenv('DISCOVERY_SCHEDULE_ENABLED', '1')
    monkeypatch.setenv('DISCOVERY_SCHEDULE_INTERVAL_HOURS', '24')
    from fastapi.testclient import TestClient
    from backend.main import create_app

    app = create_app(session_factory=session_factory, auto_init_db=False)
    with TestClient(app) as c:
        resp = c.get('/api/health/ready')
        assert resp.status_code == 200
