# -*- coding: utf-8 -*-
"""C9.16 · 全站去人为限制与 Agent 自主搜索松绑测试（100% 离线）。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pymupdf
from pydantic import ValidationError
import pytest

from backend import models as m
from backend.schemas import DiscoveryAiSearchIn, ProfileConfirmRequest, SmartIntakeRequest
from backend.services import dictionary as dict_svc
from backend.services import enterprise as ent_svc
from backend.services import profile as prof_svc
from backend.services.policy_discovery_agent import (
    _ensure_site_gov_query,
    run_ai_policy_discovery,
    validate_strict_gov_url,
)
from backend.version import APP_VERSION
from core.llm_gateway import LLMResponse
from core.policy_react_agent import (
    MAX_REACT_ROUNDS,
    MAX_TOOLS_PER_ROUND,
    PolicyToolContext,
    WEB_SEARCH_MAX_CALLS_PER_QUESTION,
    WEB_SEARCH_TIMEOUT_SECONDS,
    has_external_web_intent,
    tool_web_search_gov,
)
from core.source_guard import ALLOWED_DOMAIN_SUFFIXES, SourceGuardError, validate_source_url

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
    def __init__(self, handler, **_kw):
        self._handler = handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def stream(self, method: str, url: str, **kwargs):
        return self._handler(method, url, **kwargs)


class _SimpleLlm:
    def __init__(self, replies: list[str]):
        self._replies = list(replies)
        self.calls: list[dict] = []

    def chat(self, messages, **_kw):
        self.calls.append({'messages': messages})
        txt = self._replies.pop(0) if self._replies else '{}'
        return LLMResponse(content=txt, model='mock-flash', prompt_tokens=10, completion_tokens=10)


def test_c9_16_react_unshackle_dedup_limit_and_safety_net(session_factory, monkeypatch: pytest.MonkeyPatch) -> None:
    assert MAX_REACT_ROUNDS == 12
    assert MAX_TOOLS_PER_ROUND == 5
    assert WEB_SEARCH_MAX_CALLS_PER_QUESTION == 10
    assert WEB_SEARCH_TIMEOUT_SECONDS == 15.0

    # 1. 未配置搜索引擎时仍优雅降级不报错
    monkeypatch.delenv('DISCOVERY_SEARCH_PROVIDER', raising=False)
    monkeypatch.delenv('DISCOVERY_SEARCH_ENDPOINT', raising=False)
    monkeypatch.delenv('DISCOVERY_SEARCH_API_KEY', raising=False)
    with session_factory() as s:
        ctx_off = PolicyToolContext(session=s, tenant_id=1, question='高新技术企业认定条件', question_type='policy_fact')
        ok0, sum0, obs0 = tool_web_search_gov(1, ctx_off, {'query': '高企认定'})
        assert ok0 is False and sum0 == '当前环境未开启公网政策检索' and obs0 == '当前环境未开启公网政策检索'

    # 2. 开启引擎后：无需「最新/外部」正则词即可自主联网，支持 limit=8、同词去重提示、跨轮换词至上限 10 次
    monkeypatch.setenv('DISCOVERY_SEARCH_PROVIDER', 'searxng')
    monkeypatch.setenv('DISCOVERY_SEARCH_ENDPOINT', 'http://searxng:8080/search')
    seen_calls: list[tuple[str, int]] = []

    def _fake_search(q: str, limit: int = 8):
        seen_calls.append((q, limit))
        return (
            [
                {'url': f'https://www.cas.ac.cn/p/{i}.html', 'anchor_text': f'科研政策条目 {i}：{q}'}
                for i in range(1, 10)
            ],
            None,
        )

    with session_factory() as s:
        # 故意使用不含「最新/外部/近期」等旧正则词的问题
        q_plain = '中科院软件所科研项目申报有什么资助标准？'
        assert has_external_web_intent(q_plain) is False
        ctx = PolicyToolContext(
            session=s,
            tenant_id=1,
            question=q_plain,
            question_type='policy_fact',
            web_search_fn=_fake_search,
        )

        ok1, sum1, obs1 = tool_web_search_gov(1, ctx, {'query': '中科院 软件 资助'})
        assert ok1 is True
        assert seen_calls[-1] == ('中科院 软件 资助', 8)
        assert '8 条' in sum1
        assert '8. 科研政策条目 8' in obs1
        assert '9. 科研政策条目 9' not in obs1

        # 完全相同检索词（忽略空白/大小写差异）二次调用被去重提示拦截，不重复发请求
        calls_before = len(seen_calls)
        ok_dup, sum_dup, _ = tool_web_search_gov(1, ctx, {'query': '  中科院  软件  资助  '})
        assert ok_dup is False and '已检索过' in sum_dup
        assert len(seen_calls) == calls_before

        # 换词继续调用直至上限 10 次（第 2..10 次均成功）
        for idx in range(2, WEB_SEARCH_MAX_CALLS_PER_QUESTION + 1):
            ok_i, _, _ = tool_web_search_gov(1, ctx, {'query': f'国家自然基金 政策 换词{idx}'})
            assert ok_i is True
        assert len(seen_calls) == WEB_SEARCH_MAX_CALLS_PER_QUESTION

        # 第 11 次触发安全网上限拦截
        ok_over, sum_over, _ = tool_web_search_gov(1, ctx, {'query': '超出上限的新关键词'})
        assert ok_over is False and '上限' in sum_over
        assert len(seen_calls) == WEB_SEARCH_MAX_CALLS_PER_QUESTION


def test_c9_16_domain_whitelist_and_discovery_unshackle(
    session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert ALLOWED_DOMAIN_SUFFIXES == ('.gov.cn', '.edu.cn', '.org.cn', '.ac.cn')

    # 1. 官方/科研域名全部放行；商业域名、公众号与私网/回环 IP 继续拦截
    for good_url in (
        'https://www.gov.cn/zhengce/a.htm',
        'https://www.tsinghua.edu.cn/info/1.htm',
        'https://www.nsfc.org.cn/notice/2.htm',
        'https://www.cas.ac.cn/tzgg/3.htm',
    ):
        assert validate_source_url(good_url) == good_url
        assert validate_strict_gov_url(good_url) == good_url

    for bad_url in (
        'https://example.com/policy.html',
        'https://mp.weixin.qq.com/s/xyz',
        'http://127.0.0.1/admin',
        'http://10.0.0.1/internal',
        'http://localhost:8080/x',
    ):
        with pytest.raises(SourceGuardError):
            validate_source_url(bad_url)
        with pytest.raises(SourceGuardError):
            validate_strict_gov_url(bad_url)

    # 2. _ensure_site_gov_query 不再强拼 site:gov.cn；保留空白规范化与 max_len 截断
    assert _ensure_site_gov_query('高校  科研基金  申报') == '高校 科研基金 申报'
    assert _ensure_site_gov_query('') == ''
    assert len(_ensure_site_gov_query('长词' * 50, max_len=70)) <= 70

    # 3. DiscoveryAiSearchIn 无 50 条封顶
    req = DiscoveryAiSearchIn(query='高校科研基金与软件补贴', max_candidates=200)
    assert req.max_candidates == 200
    with pytest.raises(ValidationError):
        DiscoveryAiSearchIn(query='高校科研基金', max_candidates=0)

    # 4. run_ai_policy_discovery 不再截断 6 个栏目或 50 条候选
    monkeypatch.setenv('PI_STORAGE_ROOT', str(tmp_path / 'storage'))
    monkeypatch.delenv('DISCOVERY_SEARCH_ENDPOINT', raising=False)
    monkeypatch.delenv('DISCOVERY_SEARCH_API_KEY', raising=False)

    visited_lists: list[str] = []
    channels = []
    routes: dict[str, _StreamResp] = {}
    for i in range(1, 9):  # 8 个全国栏目（> 原 6 个上限）
        list_url = f'https://www.cas.ac.cn/ch{i}/list.html'
        detail_url = f'https://www.cas.ac.cn/ch{i}/p{i}.html'
        channels.append({
            'channel_id': f'CH-AC-{i}',
            'source_id': f'SRC-AC-{i}',
            'source_name': f'科研院所栏目{i}',
            'publisher': '中国科学院',
            'level': 'national',
            'region_code': '000000',
            'region_name': '全国',
            'list_url': list_url,
            'default_policy_type': '研发创新',
            'link_pattern': None,
            'site_search_url': None,
            'enabled': True,
        })
        routes[list_url] = _StreamResp(
            200,
            {'content-type': 'text/html; charset=utf-8'},
            f'<html><body><a href="{detail_url}">2026年科研基金项目申报通知第{i}号</a></body></html>'.encode('utf-8'),
        )
        routes[detail_url] = _StreamResp(
            200,
            {'content-type': 'text/html; charset=utf-8'},
            (
                f'<html><head><title>2026年科研基金项目申报通知第{i}号</title></head><body>'
                f'<h1>2026年科研基金项目申报通知第{i}号</h1>'
                f'<p>第一条 面向高校与科研团队开展第{i}批科研基金项目申报，符合条件单位最高资助{i * 50}万元，'
                f'具体申报条件与截止时间按本通知执行并公开公示。' + ('科研经费合规管理要求详阅细则。' * 4) + '</p>'
                '</body></html>'
            ).encode('utf-8'),
        )

    def _handler(_m: str, u: str, **_kw):
        if u.endswith('/list.html'):
            visited_lists.append(u)
        return routes[u]

    monkeypatch.setattr('backend.services.policy_discovery_agent.load_discovery_channels', lambda: channels)
    with session_factory() as session:
        if session.get(m.Region, '000000') is None:
            session.add(m.Region(region_code='000000', region_name='全国', level='national'))
            session.commit()
        adm = session.query(m.User).filter_by(username='admin').first()
        llm_replies = [json.dumps({'region_codes': ['000000'], 'keywords': ['科研基金', '申报']})] + [
            json.dumps({'title': f'科研基金项目第{i}号', 'region_code': '000000', 'policy_type': '研发创新'})
            for i in range(1, 10)
        ]
        res = run_ai_policy_discovery(
            session,
            query='科研基金申报通知',
            max_candidates=60,
            actor={'sub': 'admin', 'role': 'admin', 'uid': int(adm.id), 'tenant_id': int(adm.tenant_id)},
            llm_client=_SimpleLlm(llm_replies),
            resolver=lambda _h: ['114.114.114.114'],
            http_client_factory=lambda **kw: _StreamClient(_handler, **kw),
        )
        session.commit()
        assert len(visited_lists) == 8  # 覆盖全部 8 个栏目，不再截断至 6
        assert res['run']['new_candidates_count'] == 8


def test_c9_16_manual_import_pdf_md_magic_and_over_10mb(
    client,
    session_factory,
    admin_token,
    auth_headers,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('PI_STORAGE_ROOT', str(tmp_path / 'storage'))
    ah = auth_headers(admin_token)
    with session_factory() as s:
        s.merge(m.Region(region_code='110000', region_name='北京市', level='provincial'))
        s.merge(m.PolicySource(
            source_id='SRC-C916-CAS',
            source_name='中国科学院官网',
            source_url='https://www.cas.ac.cn/',
            status='active',
        ))
        s.commit()

    # 1. 合法文本型 .pdf 导入成功并切片
    doc = pymupdf.open()
    pg = doc.new_page()
    pg.insert_text((72, 72), 'Section 1 CAS research project grant funding policy guide 2026.', fontsize=12)
    pdf_bytes = doc.tobytes()
    doc.close()
    r_pdf = client.post(
        '/api/policies/import',
        data={'title': '中科院文本型PDF指南', 'source_id': 'SRC-C916-CAS', 'region_code': '110000', 'policy_type': '研发创新'},
        files={'file': ('guide.pdf', pdf_bytes, 'application/pdf')},
        headers=ah,
    )
    assert r_pdf.status_code == 201, r_pdf.text
    assert r_pdf.json()['clause_count'] >= 1

    # 2. Markdown .md 导入成功
    md_bytes = '# 科研基金申报指南\n\n第一条 支持高校与科研团队开展前沿基础研究与关键技术攻关。\n'.encode('utf-8')
    r_md = client.post(
        '/api/policies/import',
        data={'title': 'Markdown格式科研政策', 'source_id': 'SRC-C916-CAS', 'region_code': '110000', 'policy_type': '研发创新'},
        files={'file': ('policy.md', md_bytes, 'text/markdown')},
        headers=ah,
    )
    assert r_md.status_code == 201, r_md.text
    assert r_md.json()['clause_count'] >= 2

    # 3. 伪造 .pdf 魔数拦截 -> 422 invalid_file_magic
    r_fake = client.post(
        '/api/policies/import',
        data={'title': '伪造PDF', 'source_id': 'SRC-C916-CAS', 'region_code': '110000', 'policy_type': '研发创新'},
        files={'file': ('evil.pdf', b'not-pdf-header-html', 'application/pdf')},
        headers=ah,
    )
    assert r_fake.status_code == 422 and r_fake.json()['detail']['code'] == 'invalid_file_magic'

    # 4. 空白/无文本层 .pdf 清晰提示「纯图片扫描件」
    bdoc = pymupdf.open()
    bdoc.new_page()
    blank_bytes = bdoc.tobytes()
    bdoc.close()
    r_blank = client.post(
        '/api/policies/import',
        data={'title': '扫描件PDF', 'source_id': 'SRC-C916-CAS', 'region_code': '110000', 'policy_type': '研发创新'},
        files={'file': ('blank.pdf', blank_bytes, 'application/pdf')},
        headers=ah,
    )
    assert r_blank.status_code == 422
    assert r_blank.json()['detail']['code'] == 'extracted_text_too_short'
    assert '纯图片扫描件' in r_blank.json()['detail']['message']

    # 5. 超 10 MB 的 .txt 不再触发 413 file_too_large
    big_txt = ('第一条 面向北京市高校与企业开放大型专项申报指南。\n' + 'B' * (10 * 1024 * 1024 + 128)).encode('utf-8')
    r_big = client.post(
        '/api/policies/import',
        data={'title': '超10MB纯文本政策', 'source_id': 'SRC-C916-CAS', 'region_code': '110000', 'policy_type': '研发创新'},
        files={'file': ('large.txt', big_txt, 'text/plain')},
        headers=ah,
    )
    assert r_big.status_code == 201, r_big.text


def test_c9_16_enterprise_unshackle_long_intro_and_custom_tags(session_factory) -> None:
    # 1. Schema 不再拦 15000 字 intro 与 >30 项标签
    long_intro = '北京研发团队专注工业软件与商用密码安全。' * 800  # > 15000 字
    assert len(long_intro) > 15000
    s_req = SmartIntakeRequest(name='北京智安科研团队', intro=long_intro)
    assert len(s_req.intro or '') == len(long_intro)

    custom_pts = ['资质认定', '科研项目', '基金资助'] + [f'自定义类型{i}' for i in range(1, 33)]
    custom_kws = ['工业软件', '商用密码', '人工智能安全'] + [f'业务词{i}' for i in range(1, 35)]
    custom_quals = ['高新技术企业', '重点实验室'] + [f'资质项{i}' for i in range(1, 35)]
    c_req = ProfileConfirmRequest(
        region_code='110000',
        industry_code='I65',
        policy_types=custom_pts,
        keywords=custom_kws,
        qualifications=custom_quals,
    )
    assert len(c_req.policy_types) == 35
    assert len(c_req.keywords) == 37
    assert len(c_req.qualifications) == 36

    # 2. dictionary 归一化保留自定义中文业务词（同时保留已知别名映射）并过滤纯标点/超长垃圾项
    norm_pts = dict_svc.normalize_policy_types(['资质认定', '科研项目', '基金资助', '!!!', 'x' * 65, '科研项目'])
    assert norm_pts == ['资质认定', '科研项目', '基金资助']
    norm_kws = dict_svc.normalize_keywords(['AI', '工业软件', '商用密码', '人工智能安全', '量子计算', '---', '\x00坏词'])
    assert norm_kws == ['人工智能', '工业软件', '密码', '人工智能安全', '量子计算']
    norm_quals = dict_svc.normalize_qualifications(['高企', '国家级重点实验室', '。。。', 'y' * 65])
    assert norm_quals == ['高新技术企业', '国家级重点实验室']

    # 3. smart_intake 接收 15000 字 intro 不报 422，且 LLM 入口软裁剪至 <= 12000 字
    captured_msgs: list[list[dict]] = []

    class _CaptureGw:
        def chat(self, messages, **_kw):
            captured_msgs.append(messages)
            return SimpleNamespace(content=json.dumps({
                'region_code': '110000',
                'industry_code': 'I65',
                'policy_types': ['科研项目', '基金资助'],
                'keywords': ['工业软件', '商用密码', '人工智能安全'],
                'qualifications': ['高企', '重点实验室'],
            }, ensure_ascii=False))

    with session_factory() as s:
        s.merge(m.Region(region_code='110000', region_name='北京市', level='provincial'))
        s.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', is_selectable=True))
        s.commit()

        res = ent_svc.smart_intake(s, 1, '北京智安科研团队', intro=long_intro, gateway=_CaptureGw())
        assert res['mode'] == 'llm'
        assert res['draft']['policy_types'] == ['科研项目', '基金资助']
        assert res['draft']['keywords'] == ['工业软件', '密码', '人工智能安全']
        assert res['draft']['qualifications'] == ['高新技术企业', '重点实验室']

        sent_user = json.loads(captured_msgs[0][1]['content'])
        assert len(sent_user['intro']) == ent_svc.LLM_INTRO_BUDGET_CHARS == 12000

        # 4. create_enterprise & confirm_profile 传入 >30 项自定义标签全部落库保留
        actor = {'sub': 'admin', 'role': 'admin', 'tenant_id': 1}
        ent_out = ent_svc.create_enterprise(
            s,
            1,
            {
                'name': '超30标签测试实体',
                'region_code': '110000',
                'industry_code': 'I65',
                'policy_types': custom_pts,
                'keywords': custom_kws,
                'qualifications': custom_quals,
            },
            actor,
        )
        assert len(ent_out['policy_types']) == 35
        assert len(ent_out['keywords']) == 37
        assert len(ent_out['qualifications']) == 36

        conf_out = prof_svc.confirm_profile(
            s,
            1,
            ent_out['id'],
            {
                'region_code': '110000',
                'industry_code': 'I65',
                'policy_types': custom_pts,
                'keywords': custom_kws,
                'qualifications': custom_quals,
            },
            actor,
        )
        s.commit()
        assert conf_out['profile_status'] == 'confirmed'
        assert len(conf_out['policy_types']) == 35
        assert '科研项目' in conf_out['policy_types'] and '基金资助' in conf_out['policy_types']
        assert len(conf_out['keywords']) == 37
        assert '工业软件' in conf_out['keywords'] and '商用密码' in conf_out['keywords']
        assert len(conf_out['qualifications']) == 36


def test_c9_16_version_and_frontend_unshackle_guards() -> None:
    assert APP_VERSION == '1.0.0'
    pkg = ROOT / 'frontend/package.json'
    if pkg.is_file():
        assert json.loads(pkg.read_text(encoding='utf-8'))['version'] == '1.0.0'

    pol_vue = ROOT / 'frontend/src/views/PoliciesView.vue'
    if pol_vue.is_file():
        txt = pol_vue.read_text(encoding='utf-8')
        assert '10 * 1024 * 1024' not in txt
        assert 'accept=".html,.htm,.txt,.md,.docx,.pdf"' in txt
        assert '.ac.cn' in txt

    ent_vue = ROOT / 'frontend/src/views/EnterprisesView.vue'
    if ent_vue.is_file():
        txt = ent_vue.read_text(encoding='utf-8')
        assert 'maxlength="2000"' not in txt
        assert '最多 2000 字' not in txt
        assert 'draftEdit.policy_types' in txt and 'allow-create' in txt

    disc_vue = ROOT / 'frontend/src/components/DiscoveryPanel.vue'
    if disc_vue.is_file():
        txt = disc_vue.read_text(encoding='utf-8')
        assert '<el-input-number' in txt
        assert '最多 50 条' not in txt
        assert '.ac.cn' in txt
