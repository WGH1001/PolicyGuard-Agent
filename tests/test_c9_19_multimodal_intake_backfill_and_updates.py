# -*- coding: utf-8 -*-
"""C9.19 · 多模态文件/官网智能建档、政策库仅外链补齐与官网版本更新巡检测试（100% 离线）。"""
from __future__ import annotations

from datetime import datetime
import io
import json
from pathlib import Path
from types import SimpleNamespace

from docx import Document
import pymupdf
import pytest

from backend import auth as auth_mod
from backend import models as m
from backend.services import enterprise as ent_svc
from backend.services import policy as pol_svc
from backend.services import policy_update as upd_svc
from backend.version import APP_VERSION
from core.citation_gate import INTERPRETATION_SECTIONS, validate_citations
from core.clause_diff import compute_clause_diff
from core.source_guard import (
    PUBLIC_LOGIN_WALL_MESSAGE,
    SourceGuardError,
    safe_fetch_public_url,
    validate_public_http_url,
    validate_source_url,
)
from core.text_normalize import extract_text_bj27, sha256_bytes, sha256_text

ROOT = Path(__file__).resolve().parents[1]


class _FakeResp:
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


class _FakeClient:
    def __init__(self, handler, **_kw):
        self._handler = handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def stream(self, method: str, url: str, **kwargs):
        return self._handler(method, url, **kwargs)


def _seed_c919_dicts(session) -> None:
    for rc, rn, lv, pc in (
        ('000000', '全国', 'national', None),
        ('110000', '北京市', 'provincial', '000000'),
        ('210000', '辽宁省', 'provincial', '000000'),
        ('210100', '沈阳市', 'municipal', '210000'),
    ):
        session.merge(m.Region(region_code=rc, region_name=rn, level=lv, parent_code=pc))
    session.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', is_selectable=True))
    session.merge(m.Industry(industry_code='M73', industry_name='研究和试验发展', is_selectable=True))
    session.merge(m.PolicySource(
        source_id='SRC-C919-GOV',
        source_name='北京市科委官方门户',
        publisher='北京市科学技术委员会',
        source_url='https://kw.beijing.gov.cn/',
        access_mode='official_fetch',
        level='provincial',
        region_scope='北京市',
        status='active',
        origin='ledger',
    ))


def _make_docx_bytes(lines: list[str]) -> bytes:
    doc = Document()
    for ln in lines:
        doc.add_paragraph(ln)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_pdf_bytes(text_lines: list[str]) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    y = 72
    for ln in text_lines:
        page.insert_text((72, y), ln, fontsize=11)
        y += 20
    data = doc.tobytes()
    doc.close()
    return data


def _seed_confirmed_profile(client, session_factory, ah) -> int:
    ent = client.post(
        '/api/enterprises',
        json={'name': '北京核验测试企业', 'region_code': '110000', 'industry_code': 'I65'},
        headers=ah,
    ).json()
    client.post(f"/api/enterprises/{ent['id']}/activate", headers=ah)
    client.post(
        f"/api/enterprises/{ent['id']}/profile/confirm",
        json={'region_code': '110000', 'industry_code': 'I65'},
        headers=ah,
    )
    with session_factory() as s:
        return int(s.query(m.EnterpriseProfile).filter_by(enterprise_id=ent['id']).first().id)


# ── 1. 通用公网安全抓取与 SSRF / 登录墙校验 ───────────────────────────────────

def test_c9_19_public_url_guard_ssrf_and_login_wall() -> None:
    # 既有官方来源校验保持严格受控
    assert validate_source_url('https://kw.beijing.gov.cn/p/1.html') == 'https://kw.beijing.gov.cn/p/1.html'
    with pytest.raises(SourceGuardError):
        validate_source_url('https://www.shuangpai.cn/about')

    # 公网主页放行普通企业官网与高校主页（不限 .gov.cn）
    assert validate_public_http_url('https://www.shuangpai.cn/about') == 'https://www.shuangpai.cn/about'
    assert validate_public_http_url('http://lab.bjtu.edu.cn/team') == 'http://lab.bjtu.edu.cn/team'

    # 强制拦截非 HTTP(S)、凭据、IP 字面量、localhost 与单标签内网名
    for bad in (
        'file:///etc/passwd',
        'ftp://example.com/a.txt',
        'https://user:pass@example.com/about',
        'http://127.0.0.1/secret',
        'http://10.0.0.1/internal',
        'http://[::1]/admin',
        'http://localhost:8080/x',
        'http://redis:6379/',
    ):
        with pytest.raises(SourceGuardError):
            validate_public_http_url(bad)

    # DNS 命中私网与 Fake-IP 拦截
    r_priv = safe_fetch_public_url(
        'https://corp.example.com/about',
        resolver=lambda _h: ['10.0.0.8'],
    )
    assert r_priv['ok'] is False and r_priv['status'] == 'ssrf_blocked'

    r_loop = safe_fetch_public_url(
        'https://corp.example.com/about',
        resolver=lambda _h: ['127.0.0.1'],
    )
    assert r_loop['ok'] is False and r_loop['status'] == 'ssrf_blocked'

    r_fake = safe_fetch_public_url(
        'https://corp.example.com/about',
        resolver=lambda _h: ['198.18.0.2'],
    )
    assert r_fake['ok'] is False and r_fake['status'] == 'fake_ip'

    # 重定向跳往内网地址被逐跳重验拦截
    r_redir = safe_fetch_public_url(
        'https://corp.example.com/start',
        resolver=lambda _h: ['93.184.216.34'],
        http_client_factory=lambda **kw: _FakeClient(
            lambda _m, _u: _FakeResp(302, {'location': 'http://127.0.0.1/admin'}, b''),
            **kw,
        ),
    )
    assert r_redir['ok'] is False and r_redir['status'] == 'ssrf_blocked'

    # 企查查 / 天眼查 / 401 / 403 / 滑块页 返回清晰登录墙中文提示
    for wall_url in ('https://www.qcc.com/firm/123.html', 'https://www.tianyancha.com/company/456'):
        r_wall = safe_fetch_public_url(wall_url)
        assert r_wall['ok'] is False
        assert r_wall['status'] == 'login_wall'
        assert r_wall['error'] == PUBLIC_LOGIN_WALL_MESSAGE

    r_403 = safe_fetch_public_url(
        'https://corp.example.com/private',
        resolver=lambda _h: ['93.184.216.34'],
        http_client_factory=lambda **kw: _FakeClient(
            lambda _m, _u: _FakeResp(403, {'content-type': 'text/html'}, b'Forbidden'),
            **kw,
        ),
    )
    assert r_403['ok'] is False and r_403['status'] == 'login_wall'
    assert r_403['error'] == PUBLIC_LOGIN_WALL_MESSAGE

    r_slider = safe_fetch_public_url(
        'https://corp.example.com/verify',
        resolver=lambda _h: ['93.184.216.34'],
        http_client_factory=lambda **kw: _FakeClient(
            lambda _m, _u: _FakeResp(
                200,
                {'content-type': 'text/html; charset=utf-8'},
                '<html><body><p>请先登录并完成滑动验证后查看企业信息</p></body></html>'.encode('utf-8'),
            ),
            **kw,
        ),
    )
    assert r_slider['ok'] is False and r_slider['status'] == 'login_wall'
    assert r_slider['error'] == PUBLIC_LOGIN_WALL_MESSAGE

    # 公网正常抓取成功
    html_ok = (
        '<html><head><title>双湃智安科技 - 官网</title></head><body>'
        '<h1>北京双湃智安科技有限公司</h1>'
        '<p>专注网络安全、数据安全与人工智能安全产品研发，位于北京市，已获高新技术企业认定。</p>'
        '</body></html>'
    ).encode('utf-8')
    r_ok = safe_fetch_public_url(
        'https://www.shuangpai.cn/about',
        resolver=lambda _h: ['93.184.216.34'],
        http_client_factory=lambda **kw: _FakeClient(
            lambda _m, _u: _FakeResp(200, {'content-type': 'text/html; charset=utf-8'}, html_ok),
            **kw,
        ),
    )
    assert r_ok['ok'] is True
    assert '网络安全' in r_ok['text']
    assert r_ok['page_title'] == '北京双湃智安科技有限公司'


# ── 2. 多模态文件阅后即焚解析、PII 脱敏、9 键科研元数据与官网建档 ─────────────

def test_c9_19_multimodal_upload_burn_after_read_pii_and_research_9keys(
    client,
    session_factory,
    admin_token,
    auth_headers,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage_dir = tmp_path / 'storage_c919'
    storage_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage_dir))
    monkeypatch.delenv('PRIVATE_API_KEY', raising=False)

    ah = auth_headers(admin_token)
    with session_factory() as s:
        _seed_c919_dicts(s)
        s.commit()

    # 2.1 POST /api/enterprises 对 multipart 仍严格返回 415 unsupported_media_type
    r_415 = client.post(
        '/api/enterprises',
        files={'file': ('intro.txt', b'hello', 'text/plain')},
        headers=ah,
    )
    assert r_415.status_code == 415
    assert r_415.json()['detail']['code'] == 'unsupported_media_type'

    # 2.2 /smart-intake/upload 鉴权、禁传 tenant_id 与伪装魔数拦截
    assert client.post('/api/enterprises/smart-intake/upload').status_code == 401
    r_tid = client.post(
        '/api/enterprises/smart-intake/upload',
        data={'tenant_id': '1'},
        files={'file': ('a.txt', '北京测试'.encode('utf-8'), 'text/plain')},
        headers=ah,
    )
    assert r_tid.status_code == 422 and r_tid.json()['detail']['code'] == 'tenant_id_not_allowed'

    r_bad_magic = client.post(
        '/api/enterprises/smart-intake/upload',
        files={'file': ('fake.pdf', b'not-a-pdf', 'application/pdf')},
        headers=ah,
    )
    assert r_bad_magic.status_code == 422 and r_bad_magic.json()['detail']['code'] == 'invalid_file_magic'

    # 2.3 含全量 PII 与科研团队公开简历的 .txt / .docx / .pdf 上传测试
    pii_phone = '13812345678'
    pii_email = 'leader_secret@bjtu.edu.cn'
    pii_id = '11010519491231002X'
    pii_bank = '6222020200112233445'
    pii_birth = '1978-05-16'
    pii_addr = '北京市海淀区私密家属楼88号'

    cv_lines = [
        '北京交通大学工业互联网安全研究中心公开简介',
        '所在地区：北京市。同时在辽宁省、沈阳市开展产学研协同落地。',
        '带头人：陶耀东，教授、博士生导师、中心主任。',
        f'联系电话：{pii_phone}，邮箱：{pii_email}，出生日期：{pii_birth}',
        f'身份证号：{pii_id}，银行卡号：{pii_bank}，家庭住址：{pii_addr}',
        '核心研究方向：工业互联网安全、工控安全、工业软件、商用密码、人工智能安全。',
        '学术任职：中国通信学会工业互联网安全专委会委员、工业信息安全产业发展联盟专家。',
        '主持工信部工业互联网创新发展工程项目及国家自然科学基金重点项目。',
        '荣获省部级科学技术进步奖一等奖。',
        '产学研协同企业：北京双湃智安科技有限公司。',
    ]
    txt_bytes = '\n'.join(cv_lines).encode('utf-8')
    docx_bytes = _make_docx_bytes(cv_lines)
    pdf_bytes = _make_pdf_bytes([
        'Beijing Jiaotong University Industrial Internet Security Research Center',
        'Region: Beijing, Liaoning, Shenyang. Focus: cybersecurity, AI, software R&D.',
        f'Phone: {pii_phone} Email: {pii_email} ID: {pii_id}',
    ])

    # 模拟无 Key 确定性抽取（.txt 与 .docx）
    monkeypatch.setattr(
        ent_svc.llm_gateway,
        'get_llm_client',
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('未配置环境变量 PRIVATE_API_KEY')),
    )

    for fname, content, mime in (
        ('team_cv.txt', txt_bytes, 'text/plain'),
        ('team_cv.docx', docx_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
    ):
        resp = client.post(
            '/api/enterprises/smart-intake/upload',
            data={'subject_type': 'research_team'},
            files={'file': (fname, content, mime)},
            headers=ah,
        )
        assert resp.status_code == 200, (fname, resp.text)
        body = resp.json()
        assert body['provenance']['input_source'] == 'file_upload'
        assert body['provenance']['file_discarded'] is True
        draft = body['draft']
        assert draft['subject_type'] == 'research_team'
        assert '北京交通大学工业互联网安全研究中心' in draft['name']
        assert draft['region_code'] == '110000'
        assert draft['industry_code'] == 'M73'
        rm = draft['research_meta']
        assert rm is not None
        assert rm['institution'] == '北京交通大学工业互联网安全研究中心'
        assert rm['leader_name'] == '陶耀东'
        assert '教授' in (rm['leader_title'] or '')
        assert '工业互联网安全' in rm['research_fields']
        assert len(rm['academic_roles']) >= 1
        assert len(rm['prior_projects']) >= 1
        assert len(rm['awards']) >= 1
        assert '北京双湃智安科技有限公司' in rm['collab_enterprises']
        assert '210000' in rm['secondary_regions'] and '210100' in rm['secondary_regions']

        # 响应与审计中严禁出现任何 PII 明文
        serialized = json.dumps(body, ensure_ascii=False)
        for pii in (pii_phone, pii_email, pii_id, pii_bank, pii_birth, pii_addr):
            assert pii not in serialized

    # 验证 .pdf 上传（配合 mock LLM 检查出口已脱敏且 9 键回填 + 省市中文名转编码）
    seen_llm_msgs: list[list[dict]] = []

    class _MockResearchGw:
        def chat(self, messages, **_kw):
            seen_llm_msgs.append(messages)
            return SimpleNamespace(content=json.dumps({
                'name': '北京交通大学工业互联网安全研究中心',
                'region_code': '北京市',
                'industry_code': 'M73',
                'policy_types': ['研发创新', '科研项目'],
                'keywords': ['工业互联网安全', '商用密码'],
                'research_meta': {
                    'institution': '北京交通大学工业互联网安全研究中心',
                    'leader_name': '陶耀东',
                    'leader_title': '教授 / 博导',
                    'research_fields': ['工业互联网安全', '工控安全', '商用密码'],
                    'academic_roles': ['中国通信学会专委会委员'],
                    'prior_projects': ['国家重点研发计划工业控制安全专项'],
                    'awards': ['省部级科技进步一等奖'],
                    'collab_enterprises': ['北京双湃智安科技有限公司'],
                    'secondary_regions': ['辽宁省', '沈阳市'],
                },
            }, ensure_ascii=False))

    monkeypatch.setattr(ent_svc.llm_gateway, 'get_llm_client', lambda *a, **kw: _MockResearchGw())
    r_pdf = client.post(
        '/api/enterprises/smart-intake/upload',
        data={'subject_type': 'research_team'},
        files={'file': ('team_cv.pdf', pdf_bytes, 'application/pdf')},
        headers=ah,
    )
    assert r_pdf.status_code == 200, r_pdf.text
    pdf_body = r_pdf.json()
    assert pdf_body['mode'] == 'llm'
    assert pdf_body['provenance']['file_discarded'] is True
    assert pdf_body['draft']['research_meta']['secondary_regions'] == ['210000', '210100']
    # 送入 LLM 的消息必须已完成脱敏
    llm_sent = json.dumps(seen_llm_msgs[-1], ensure_ascii=False)
    for pii in (pii_phone, pii_email, pii_id):
        assert pii not in llm_sent

    # 验证阅后即焚：data/storage 下 0 残留文件，enterprises / qa_attachments 表 0 写入，审计日志无 PII
    assert list(storage_dir.rglob('*')) == []
    with session_factory() as s:
        assert s.query(m.Enterprise).count() == 0
        assert s.query(m.QaAttachment).count() == 0
        logs = s.query(m.AuditLog).filter_by(action='enterprise_smart_intake').all()
        assert len(logs) >= 3
        for lg in logs:
            for pii in (pii_phone, pii_email, pii_id, pii_bank, pii_birth, pii_addr):
                assert pii not in (lg.detail or '')

    # 2.4 POST /api/enterprises/smart-intake 传入公网 source_url（成功 + 私网拦截 + 登录墙提示）
    monkeypatch.setattr(
        ent_svc,
        'safe_fetch_public_url',
        lambda url, **_kw: {
            'ok': True,
            'status': 'ok',
            'error': None,
            'http_status': 200,
            'final_url': url,
            'content_type': 'text/html',
            'ext': '.html',
            'raw_bytes': b'ok',
            'text': '北京星河智安科技有限公司成立于北京市，深耕网络安全、数据安全与软件研发，为高新技术企业。',
            'page_title': '北京星河智安科技有限公司 - 官网',
        }
        if 'xinghe.cn' in url
        else safe_fetch_public_url(url),
    )
    monkeypatch.setattr(
        ent_svc.llm_gateway,
        'get_llm_client',
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('未配置环境变量 PRIVATE_API_KEY')),
    )
    r_url_ok = client.post(
        '/api/enterprises/smart-intake',
        json={'source_url': 'https://www.xinghe.cn/about', 'subject_type': 'enterprise'},
        headers=ah,
    )
    assert r_url_ok.status_code == 200, r_url_ok.text
    url_body = r_url_ok.json()
    assert url_body['provenance']['input_source'] == 'official_url'
    assert url_body['draft']['name'] == '北京星河智安科技有限公司'
    assert url_body['draft']['region_code'] == '110000'
    assert '网络安全' in url_body['draft']['keywords']

    # 私网 IP 与登录墙被清晰拦截
    r_priv_api = client.post(
        '/api/enterprises/smart-intake',
        json={'source_url': 'http://127.0.0.1/secret', 'subject_type': 'enterprise'},
        headers=ah,
    )
    assert r_priv_api.status_code == 422

    r_qcc_api = client.post(
        '/api/enterprises/smart-intake',
        json={'source_url': 'https://www.qcc.com/firm/abc', 'subject_type': 'enterprise'},
        headers=ah,
    )
    assert r_qcc_api.status_code == 422
    assert '登录或反爬限制' in r_qcc_api.json()['detail']['message']


# ── 3. 政策库仅外链原地补齐（URL / 文件 / 粘贴 / 批量 + citation_gate 检查 11–15）─

def test_c9_19_link_only_backfill_url_file_batch_and_citation_gate(
    client,
    session_factory,
    admin_token,
    reviewer_token,
    reader_token,
    auth_headers,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = tmp_path / 'storage_backfill'
    storage.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage))
    monkeypatch.setenv('PI_DATA_ROOT', str(tmp_path / 'no_data'))

    ah = auth_headers(admin_token)
    rh = auth_headers(reviewer_token)
    uh = auth_headers(reader_token)

    with session_factory() as s:
        _seed_c919_dicts(s)
        for pid, title, url, cstatus in (
            ('POL-LO-URL', '北京市高新技术企业外链补齐样例', 'https://kw.beijing.gov.cn/lo-url.html', 'link_only'),
            ('POL-LO-PDF', '北京市科研项目PDF补齐样例', 'https://kw.beijing.gov.cn/lo-pdf.html', 'link_only'),
            ('POL-LO-TXT', '北京市工业软件文本补齐样例', None, 'link_only'),
            ('POL-LO-BATCH1', '批量补抓成功样例', 'https://kw.beijing.gov.cn/batch-ok.html', 'link_only'),
            ('POL-LO-BATCH2', '批量补抓反爬样例', 'https://kw.beijing.gov.cn/batch-fail.html', 'link_only'),
            ('POL-ALREADY-FT', '既有完整正文政策', 'https://kw.beijing.gov.cn/ft.html', 'full_text'),
        ):
            is_lo = cstatus == 'link_only'
            s.merge(m.Policy(
                policy_id=pid,
                title=title,
                issuer='北京市科委',
                policy_type='研发创新',
                source_id='SRC-C919-GOV',
                source_url=url,
                region_code='110000',
                region_name='北京市',
                status='active',
                content_status=cstatus,
                body_status_label='正文待补充（仅外链）' if is_lo else None,
                auto_interpretation_enabled=not is_lo,
                raw_text=None if is_lo else '第一条 既有完整正文政策内容不少于二十个字用于防止覆写测试。',
                raw_text_available=not is_lo,
                raw_text_sha256=None if is_lo else sha256_text('第一条 既有完整正文政策内容不少于二十个字用于防止覆写测试。'),
            ))
        s.commit()

    prof_id = _seed_confirmed_profile(client, session_factory, ah)

    # 3.1 权限与隔离守卫（未登录 401，非 admin 403，传 tenant_id 422）
    assert client.post('/api/policies/POL-LO-URL/backfill-url').status_code == 401
    assert client.post('/api/policies/backfill-link-only-batch').status_code == 401
    for hdr in (rh, uh):
        assert client.post('/api/policies/POL-LO-URL/backfill-url', headers=hdr).status_code == 403
        assert client.post('/api/policies/POL-LO-TXT/backfill-file', json={'raw_text': '测试' * 15}, headers=hdr).status_code == 403
        assert client.post('/api/policies/backfill-link-only-batch', headers=hdr).status_code == 403
    assert client.post('/api/policies/POL-LO-URL/backfill-url?tenant_id=1', headers=ah).status_code == 422
    assert client.post('/api/policies/backfill-link-only-batch', json={'tenant_id': 1}, headers=ah).status_code == 422

    # 3.2 已是 full_text 返回 409 already_full_text，绝不覆写
    r_already = client.post('/api/policies/POL-ALREADY-FT/backfill-url', headers=ah)
    assert r_already.status_code == 409 and r_already.json()['detail']['code'] == 'already_full_text'
    r_already2 = client.post(
        '/api/policies/POL-ALREADY-FT/backfill-file',
        json={'raw_text': '第一条 企图覆盖已有正文的内容不少于二十个字。'},
        headers=ah,
    )
    assert r_already2.status_code == 409 and r_already2.json()['detail']['code'] == 'already_full_text'

    # 3.3 单篇 URL 补抓：先模拟反爬失败（不破坏原记录），再模拟成功并过 citation_gate 检查 11–15
    html_url_bytes = (
        '<html><body><h1>北京市高新技术企业外链补齐样例</h1>'
        '<p>第一条 面向本市软件和信息技术服务业企业开展高新技术企业培育资助。</p>'
        '<p>第二条 申报企业须具备自主知识产权并按年度通知要求提交申报材料。</p></body></html>'
    ).encode('utf-8')
    url_fetch_mode = {'fail': True}

    def _mock_fetch(u: str, **_kw):
        if 'batch-fail' in u or (url_fetch_mode['fail'] and 'lo-url' in u):
            return {
                'ok': False,
                'verification_status': 'anti_bot',
                'verification_error': '源站返回 HTTP 403（疑似反爬或限流）',
            }
        if 'batch-ok' in u:
            b = (
                '<html><body><p>第一条 批量补抓成功的科研协同创新政策原文内容，支持高校与企业联合攻关。</p>'
                '<p>第二条 按本市年度申报指引组织评审与资助。</p></body></html>'
            ).encode('utf-8')
            txt = extract_text_bj27(b, '.html')
            return {
                'ok': True,
                'verification_status': 'verified',
                'raw_bytes': b,
                'raw_ext': '.html',
                'final_url': u,
                'extracted_text': txt,
            }
        txt = extract_text_bj27(html_url_bytes, '.html')
        return {
            'ok': True,
            'verification_status': 'verified',
            'raw_bytes': html_url_bytes,
            'raw_ext': '.html',
            'final_url': u,
            'extracted_text': txt,
        }

    monkeypatch.setattr(pol_svc, 'fetch_and_extract_policy', _mock_fetch)

    r_url_fail = client.post('/api/policies/POL-LO-URL/backfill-url', headers=ah)
    assert r_url_fail.status_code == 200
    assert r_url_fail.json()['ok'] is False
    assert '403' in r_url_fail.json()['message']
    with session_factory() as s:
        assert s.get(m.Policy, 'POL-LO-URL').content_status == 'link_only'

    url_fetch_mode['fail'] = False
    r_url_ok = client.post('/api/policies/POL-LO-URL/backfill-url', headers=ah)
    assert r_url_ok.status_code == 200, r_url_ok.text
    u_body = r_url_ok.json()
    assert u_body['ok'] is True
    assert u_body['policy']['policy_id'] == 'POL-LO-URL'
    assert u_body['policy']['content_status'] == 'full_text'
    assert u_body['policy']['body_status_label'] is None
    assert u_body['policy']['auto_interpretation_enabled'] is True
    assert u_body['clause_count'] >= 2

    # 3.4 单篇上传文本型 PDF 与 JSON 粘贴文本原地补齐 + 重复文件 409
    pdf_bytes = _make_pdf_bytes([
        'Article 1 Beijing research team and university joint project grant policy 2026.',
        'Article 2 Eligible institutions shall submit annual application documents.',
    ])
    r_pdf = client.post(
        '/api/policies/POL-LO-PDF/backfill-file',
        files={'file': ('policy_guide.pdf', pdf_bytes, 'application/pdf')},
        headers=ah,
    )
    assert r_pdf.status_code == 200, r_pdf.text
    assert r_pdf.json()['policy']['policy_id'] == 'POL-LO-PDF'
    assert r_pdf.json()['policy']['content_status'] == 'full_text'

    # 重复上传同一份 PDF 到另一篇 link_only -> 409 duplicate_policy_file
    r_dup = client.post(
        '/api/policies/POL-LO-TXT/backfill-file',
        files={'file': ('dup.pdf', pdf_bytes, 'application/pdf')},
        headers=ah,
    )
    assert r_dup.status_code == 409 and r_dup.json()['detail']['code'] == 'duplicate_policy_file'

    r_txt = client.post(
        '/api/policies/POL-LO-TXT/backfill-file',
        json={'raw_text': '第一条 支持北京市工业软件与网络安全核心技术攻关。\n第二条 申报主体按官方指南办理。'},
        headers=ah,
    )
    assert r_txt.status_code == 200, r_txt.text
    assert r_txt.json()['policy']['policy_id'] == 'POL-LO-TXT'
    assert r_txt.json()['policy']['content_status'] == 'full_text'

    # 3.5 三种原地补齐政策全部通过 core/citation_gate.py 检查 11–15
    with session_factory() as s:
        tid = int(s.query(m.Tenant).filter_by(code='policyguard').first().id)
        for pid in ('POL-LO-URL', 'POL-LO-PDF', 'POL-LO-TXT'):
            cl = s.query(m.PolicyClause).filter_by(policy_id=pid).order_by(m.PolicyClause.seq.asc()).first()
            assert cl is not None
            payload = {
                'policy_id': pid,
                'profile_id': prof_id,
                'sections': [
                    {
                        'section': sec,
                        'content': cl.text,
                        'citations': [{
                            'clause_id': cl.clause_id,
                            'char_start': cl.char_start,
                            'char_end': cl.char_end,
                            'quote': cl.text,
                        }],
                    }
                    for sec in INTERPRETATION_SECTIONS
                ],
            }
            gate = validate_citations(s, tid, payload, enqueue_review=False)
            assert gate['publishable'] is True, (pid, gate['errors'])
            assert gate['errors'] == []

    # 3.6 批量补抓（1 成功 1 失败，事务隔离互不回滚）
    r_batch = client.post(
        '/api/policies/backfill-link-only-batch',
        json={'policy_ids': ['POL-LO-BATCH1', 'POL-LO-BATCH2']},
        headers=ah,
    )
    assert r_batch.status_code == 200, r_batch.text
    bb = r_batch.json()
    assert bb['total'] == 2 and bb['succeeded'] == 1 and bb['failed'] == 1
    with session_factory() as s:
        assert s.get(m.Policy, 'POL-LO-BATCH1').content_status == 'full_text'
        assert s.get(m.Policy, 'POL-LO-BATCH2').content_status == 'link_only'
        assert s.query(m.AuditLog).filter_by(action='policy_backfill_full_text').count() >= 4


# ── 4. 官网政策版本变更巡检、只增不改版本链、Diff 与站内通知 ──────────────────

def test_c9_19_official_update_check_version_chain_diff_and_notifications(
    client,
    session_factory,
    admin_token,
    reader_token,
    auth_headers,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = tmp_path / 'storage_updates'
    storage.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage))
    monkeypatch.setenv('PI_DATA_ROOT', str(tmp_path / 'no_data'))

    ah = auth_headers(admin_token)
    uh = auth_headers(reader_token)

    with session_factory() as s:
        _seed_c919_dicts(s)
        # 租户 B（未关注旧版政策，用于校验通知严格租户隔离）
        t2 = m.Tenant(code='c919_t2', name='未关注租户B', is_active=True)
        s.add(t2)
        s.flush()
        u2 = m.User(
            username='c919_t2_user',
            display_name='租户B用户',
            role='reader',
            tenant_id=t2.id,
            password_hash=auth_mod.hash_password('UserPass123!'),
            is_active=True,
            token_version=1,
        )
        s.add(u2)
        s.commit()
        t2_uid = int(u2.id)
        t2_id = int(t2.id)

    prof_id = _seed_confirmed_profile(client, session_factory, ah)

    # 通过官方手动导入落盘初始版本（确保旧版有完整文件、条款与行业映射）
    v1_html = (
        '<html><body><h1>北京市算力券扶持管理办法</h1>'
        '<p>第一条 对北京市注册的软件企业给予年度算力补贴，最高支持100万元。</p>'
        '<p>第二条 申报企业须具备独立法人资格且无严重失信记录。</p></body></html>'
    ).encode('utf-8')
    imp = client.post(
        '/api/policies/import',
        data={
            'title': '北京市算力券扶持管理办法',
            'source_id': 'SRC-C919-GOV',
            'region_code': '110000',
            'policy_type': '财政补贴',
            'industry_codes': 'I65',
            'source_url': 'https://kw.beijing.gov.cn/compute-voucher.html',
        },
        files={'file': ('v1.html', v1_html, 'text/html')},
        headers=ah,
    )
    assert imp.status_code == 201, imp.text
    old_pid = imp.json()['policy']['policy_id']

    # 租户 1 认领入关注台账
    r_claim = client.post('/api/watchlist', json={'policy_id': old_pid}, headers=ah)
    assert r_claim.status_code == 201, r_claim.text

    with session_factory() as s:
        old_pol_before = s.get(m.Policy, old_pid)
        old_raw_text_snapshot = old_pol_before.raw_text
        old_sha_snapshot = old_pol_before.raw_text_sha256

    # 权限与参数校验
    assert client.post(f'/api/policies/{old_pid}/check-update').status_code == 401
    assert client.post('/api/policies/check-updates-batch').status_code == 401
    assert client.post(f'/api/policies/{old_pid}/check-update', headers=uh).status_code == 403
    assert client.post('/api/policies/check-updates-batch', headers=uh).status_code == 403
    assert client.post(f'/api/policies/{old_pid}/check-update?tenant_id=1', headers=ah).status_code == 422

    # 模拟官网不同阶段响应
    v2_html = (
        '<html><body><h1>北京市算力券扶持管理办法（2026修订版）</h1>'
        '<p>第一条 对北京市注册的软件企业给予年度算力补贴，最高支持200万元。</p>'
        '<p>第二条 申报企业须具备独立法人资格且无严重失信记录。</p>'
        '<p>第三条 新增支持高校科研团队与企业联合申报算力创新应用。</p></body></html>'
    ).encode('utf-8')
    stage = {'mode': 'fail'}

    def _mock_update_fetch(u: str, **_kw):
        if stage['mode'] == 'fail':
            return {
                'ok': False,
                'verification_status': 'unreachable',
                'verification_error': '官网连接超时',
            }
        raw = v1_html if stage['mode'] == 'same' else v2_html
        txt = extract_text_bj27(raw, '.html')
        return {
            'ok': True,
            'verification_status': 'verified',
            'raw_bytes': raw,
            'raw_ext': '.html',
            'final_url': u,
            'extracted_text': txt,
            'metadata': {
                'title': '北京市算力券扶持管理办法（2026修订版）' if stage['mode'] == 'changed' else '北京市算力券扶持管理办法',
            },
        }

    monkeypatch.setattr(upd_svc, 'fetch_and_extract_policy', _mock_update_fetch)

    # 4.1 分支 A：抓取失败安全降级，不破坏旧版
    r_fail = client.post(f'/api/policies/{old_pid}/check-update', headers=ah)
    assert r_fail.status_code == 200
    assert r_fail.json()['status'] == 'fetch_failed'
    assert r_fail.json()['changed'] is False
    with session_factory() as s:
        assert s.get(m.Policy, old_pid).status == 'active'

    # 4.2 分支 B：哈希一致返回 unchanged 并刷新 last_verified_at
    stage['mode'] = 'same'
    r_same = client.post(f'/api/policies/{old_pid}/check-update', headers=ah)
    assert r_same.status_code == 200
    assert r_same.json()['status'] == 'unchanged'
    assert r_same.json()['changed'] is False
    assert r_same.json()['message'] == '官网正文核验一致，暂无更新'
    assert r_same.json()['last_verified_at'] is not None

    # 4.3 分支 C：哈希变化 -> 只增不改新建版本、旧版标 superseded 且原文完整保留、Diff 准确、推送 policy_change 通知
    stage['mode'] = 'changed'
    r_upd = client.post(f'/api/policies/{old_pid}/check-update', headers=ah)
    assert r_upd.status_code == 200, r_upd.text
    upd_body = r_upd.json()
    assert upd_body['status'] == 'updated'
    assert upd_body['changed'] is True
    new_pid = upd_body['new_policy_id']
    assert new_pid and new_pid != old_pid
    assert upd_body['diff_summary']['modified'] >= 1
    assert upd_body['diff_summary']['added'] >= 1
    assert upd_body['notified_count'] >= 1

    with session_factory() as s:
        old_pol_after = s.get(m.Policy, old_pid)
        new_pol = s.get(m.Policy, new_pid)
        assert old_pol_after.status == 'superseded'
        assert old_pol_after.raw_text == old_raw_text_snapshot
        assert old_pol_after.raw_text_sha256 == old_sha_snapshot
        assert new_pol is not None
        assert new_pol.revision_of == old_pid
        assert new_pol.supersedes == old_pid
        assert new_pol.status == 'active'
        assert new_pol.content_status == 'full_text'
        assert s.query(m.PolicyIndustry).filter_by(policy_id=new_pid, industry_code='I65').count() == 1

        # Diff 精确核验
        diff = compute_clause_diff(s, new_pid, compare_to=old_pid)
        assert diff['has_diff'] is True
        assert diff['summary']['modified'] >= 1 and diff['summary']['added'] >= 1

        # 新版通过 citation_gate 检查 11–15
        tid = int(s.query(m.Tenant).filter_by(code='policyguard').first().id)
        cl_new = s.query(m.PolicyClause).filter_by(policy_id=new_pid).order_by(m.PolicyClause.seq.asc()).first()
        gate = validate_citations(
            s,
            tid,
            {
                'policy_id': new_pid,
                'profile_id': prof_id,
                'sections': [
                    {
                        'section': sec,
                        'content': cl_new.text,
                        'citations': [{
                            'clause_id': cl_new.clause_id,
                            'char_start': cl_new.char_start,
                            'char_end': cl_new.char_end,
                            'quote': cl_new.text,
                        }],
                    }
                    for sec in INTERPRETATION_SECTIONS
                ],
            },
            enqueue_review=False,
        )
        assert gate['publishable'] is True and gate['errors'] == []

        # 租户 1 活跃用户收到 policy_change 通知且指向新版详情；未关注租户 B 收到 0 条
        t1_notifs = s.query(m.UserNotification).filter_by(tenant_id=tid, category='policy_change').all()
        assert len(t1_notifs) >= 1
        assert all(n.link_path == f'/policies/{new_pid}' for n in t1_notifs)
        assert s.query(m.UserNotification).filter_by(tenant_id=t2_id, recipient_user_id=t2_uid).count() == 0

        assert s.query(m.AuditLog).filter_by(action='policy_update_detected').count() == 1
        total_pols_after_update = s.query(m.Policy).count()

    # 通过通知接口按 policy_change 分类可正常读取
    r_ntf = client.get('/api/notifications?category=policy_change', headers=ah)
    assert r_ntf.status_code == 200, r_ntf.text
    assert r_ntf.json()['total'] >= 1
    assert r_ntf.json()['items'][0]['category'] == 'policy_change'

    # 4.4 分支 D：二次重检幂等，不重复建版
    r_again = client.post(f'/api/policies/{old_pid}/check-update', headers=ah)
    assert r_again.status_code == 200
    assert r_again.json()['status'] == 'already_recorded'
    assert r_again.json()['changed'] is False
    assert r_again.json()['existing_policy_id'] == new_pid
    with session_factory() as s:
        assert s.query(m.Policy).count() == total_pols_after_update

    # 4.5 批量巡检接口正常返回
    r_batch_upd = client.post(
        '/api/policies/check-updates-batch',
        json={'policy_ids': [new_pid, old_pid]},
        headers=ah,
    )
    assert r_batch_upd.status_code == 200, r_batch_upd.text
    bu = r_batch_upd.json()
    assert bu['checked'] == 2
    assert bu['unchanged'] == 1
    assert bu['already_recorded'] == 1


# ── 5. 版本号 1.0.0、代码卫生与前端源码锚点保护 ───────────────────────────────

def test_c9_19_version_hygiene_and_frontend_anchors() -> None:
    assert APP_VERSION == '1.0.0'
    pkg = ROOT / 'frontend/package.json'
    if pkg.is_file():
        assert json.loads(pkg.read_text(encoding='utf-8'))['version'] == '1.0.0'

    for rel in (
        'core/source_guard.py',
        'backend/services/enterprise.py',
        'backend/routers/enterprises.py',
        'backend/services/policy.py',
        'backend/services/policy_update.py',
        'backend/routers/policies.py',
        'backend/services/notifications.py',
    ):
        txt = (ROOT / rel).read_text(encoding='utf-8')
        assert 'print(' not in txt, rel
        assert 'DEMO_TENANT' not in txt, rel

    ent_vue = ROOT / 'frontend/src/views/EnterprisesView.vue'
    if ent_vue.is_file():
        txt = ent_vue.read_text(encoding='utf-8')
        # C9.19 新锚点
        assert 'smartIntakeUpload' in txt
        assert '文件仅在内存中提取公开信息并即时销毁，不落盘保存' in txt
        assert '粘贴官网 / 主页链接' in txt
        # 既有锚点零回归
        for anchor in (
            '<h2>主体画像</h2>',
            '新建主体',
            'width="176"',
            '@click="openSmartIntake()"',
            "typeof prefillName === 'string'",
            'intakeUsedIntro',
            '基于用户粘贴的公开简介 / 官网摘要抽取',
            '命中本租户已有企业档案草稿',
            '未提供公开简介，仅按企业名称推断',
            '前往政策匹配雷达 →',
            '高校科研团队',
            'research_team',
            '严禁输入手机号、邮箱、出生日期、身份证号、住址或财务/合同原件',
            'draftEdit.policy_types',
            'allow-create',
        ):
            assert anchor in txt, f'EnterprisesView.vue missing anchor: {anchor}'
        assert 'maxlength="2000"' not in txt
        assert '20 个未归档名额' not in txt

    pol_vue = ROOT / 'frontend/src/views/PoliciesView.vue'
    if pol_vue.is_file():
        txt = pol_vue.read_text(encoding='utf-8')
        assert '一键抓正文' in txt
        assert '上传补齐' in txt
        assert '批量补抓仅外链' in txt
        assert '批量检测官网更新' in txt
        assert '10 * 1024 * 1024' not in txt
        assert 'accept=".html,.htm,.txt,.md,.docx,.pdf"' in txt
        assert '.ac.cn' in txt
        assert 'cleanPolicyTitle' in txt

    det_vue = ROOT / 'frontend/src/views/PolicyDetailView.vue'
    if det_vue.is_file():
        txt = det_vue.read_text(encoding='utf-8')
        assert '检测官网更新' in txt
        assert '查看新旧条款对比' in txt
        assert '前往人工复核处理 →' in txt
        assert '针对本政策提问' in txt
        assert 'CopyActionBtn' in txt
        assert 'cleanPolicyTitle' in txt

    ntf_vue = ROOT / 'frontend/src/components/NotificationDrawer.vue'
    if ntf_vue.is_file():
        txt = ntf_vue.read_text(encoding='utf-8')
        assert 'policy_change' in txt
        assert '政策更新' in txt
