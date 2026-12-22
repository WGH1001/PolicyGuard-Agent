# -*- coding: utf-8 -*-
"""C9.6a · 重点地区官方栏目巡检、单篇 URL 直抓与统一候选池入库（100% 离线测试）。"""
from __future__ import annotations

from datetime import timedelta
import io
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pymupdf as fitz
import httpx
import pytest
from sqlalchemy import create_engine, text

from backend import models as m
from backend.services.policy_discovery import (
    cleanup_stale_discovery_cache,
    load_discovery_channels,
    sync_discovery_channel_sources,
)
from core.policy_fetcher import (
    detect_anti_bot_or_empty,
    extract_channel_links,
    extract_policy_metadata,
    fetch_and_extract_policy,
)
from core.source_guard import safe_fetch_url
from scripts.migrate_c9_6_discovery import migrate as migrate_c9_6
from scripts.package_offline_bundle import _FORBIDDEN_PARTS


class _FakeHttpClient:
    def __init__(self, handler, recorded_kwargs: list[dict] | None = None, **kwargs):
        if recorded_kwargs is not None:
            recorded_kwargs.append(dict(kwargs))
        self._handler = handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def get(self, url: str):
        return self._handler(url)


def _make_docx_bytes(paragraphs: list[str]) -> bytes:
    """构造最小有效 DOCX 字节流（100% 离线，无需额外依赖）。"""
    esc = lambda s: (s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))
    body_xml = ''.join(f'<w:p><w:r><w:t>{esc(p)}</w:t></w:r></w:p>' for p in paragraphs)
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{body_xml}</w:body></w:document>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '</Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        '</Relationships>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', content_types)
        zf.writestr('_rels/.rels', rels)
        zf.writestr('word/document.xml', doc_xml)
    return buf.getvalue()


def _make_text_pdf_bytes(lines: list[str]) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    y = 72
    for ln in lines:
        page.insert_text((72, y), ln, fontsize=11)
        y += 20
    data = doc.tobytes()
    doc.close()
    return data


def _make_scanned_pdf_bytes() -> bytes:
    """无文本层的空白页 PDF（模拟纯图片扫描件）。"""
    doc = fitz.open()
    doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data


def _seed_regions_and_industries(session_factory) -> None:
    with session_factory() as session:
        regions = [
            ('000000', '全国', 'national', None),
            ('110000', '北京市', 'provincial', '000000'),
            ('210000', '辽宁省', 'provincial', '000000'),
            ('210100', '沈阳市', 'municipal', '210000'),
        ]
        for code, name, level, parent in regions:
            if session.get(m.Region, code) is None:
                session.add(m.Region(
                    region_code=code,
                    region_name=name,
                    level=level,
                    parent_code=parent,
                ))
        if session.get(m.Industry, 'I65') is None:
            session.add(m.Industry(
                industry_code='I65',
                industry_name='软件和信息技术服务业',
                is_selectable=True,
            ))
        session.commit()


def _patch_offline_network(monkeypatch: pytest.MonkeyPatch, routes: dict[str, object]) -> list[dict]:
    """完全离线化 DNS 与 HTTP 请求（禁绝真实外网访问，同时完整跑通 safe_fetch_url 校验链路）。"""
    recorded_kwargs: list[dict] = []

    def fake_getaddrinfo(host, port=None, *args, **kwargs):
        if host == 'fake.gov.cn':
            return [(2, 1, 6, '', ('198.18.0.10', 0))]
        if host == 'loopback.gov.cn':
            return [(2, 1, 6, '', ('127.0.0.1', 0))]
        return [(2, 1, 6, '', ('114.114.114.114', 0))]

    def handler(url: str):
        target = routes.get(url)
        if target is None:
            return SimpleNamespace(status_code=404, headers={'content-type': 'text/html'}, content=b'')
        if isinstance(target, Exception):
            raise target
        if callable(target):
            return target(url)
        return target

    monkeypatch.setattr('core.source_guard.socket.getaddrinfo', fake_getaddrinfo)
    monkeypatch.setattr(
        'core.source_guard.httpx.Client',
        lambda **kw: _FakeHttpClient(handler, recorded_kwargs, **kw),
    )
    return recorded_kwargs


def test_safe_fetch_url_ssrf_redirect_fake_ip_and_size_cap() -> None:
    recorded: list[dict] = []

    def resolver_ok(host: str) -> list[str]:
        if host == 'fake.gov.cn':
            return ['198.18.0.1']
        return ['114.114.114.114']

    # 1. 商业域名与私网 IP 直接拦截
    res_bad_dom = safe_fetch_url('https://example.com/policy.html', resolver=resolver_ok)
    assert res_bad_dom['ok'] is False
    assert res_bad_dom['status'] == 'ssrf_blocked'

    res_ip = safe_fetch_url('http://127.0.0.1/policy.html', resolver=resolver_ok)
    assert res_ip['ok'] is False
    assert res_ip['status'] == 'ssrf_blocked'

    # 2. Fake-IP 198.18.0.0/15 拦截
    res_fake = safe_fetch_url('https://fake.gov.cn/p.html', resolver=resolver_ok)
    assert res_fake['ok'] is False
    assert res_fake['status'] == 'fake_ip'

    # 3. 302 重定向到私网/商业域名必须每跳重检并拦截，且 trust_env=False / follow_redirects=False
    def redirect_handler(url: str):
        if url == 'https://www.beijing.gov.cn/jump':
            return SimpleNamespace(
                status_code=302,
                headers={'location': 'http://10.0.0.5/internal'},
                content=b'',
            )
        raise AssertionError(f'should never follow blocked redirect: {url}')

    res_redir = safe_fetch_url(
        'https://www.beijing.gov.cn/jump',
        resolver=resolver_ok,
        http_client_factory=lambda **kw: _FakeHttpClient(redirect_handler, recorded, **kw),
    )
    assert res_redir['ok'] is False
    assert res_redir['status'] == 'ssrf_blocked'
    assert recorded and recorded[-1]['trust_env'] is False and recorded[-1]['follow_redirects'] is False

    # 4. 302 跳转到另一合法 *.gov.cn 且不超过 10MB 放行，超过 10MB 拒绝
    def valid_then_large(url: str):
        if url == 'https://www.beijing.gov.cn/step1':
            return SimpleNamespace(status_code=302, headers={'location': 'https://kw.beijing.gov.cn/doc.html'}, content=b'')
        if url == 'https://kw.beijing.gov.cn/doc.html':
            return SimpleNamespace(
                status_code=200,
                headers={'content-type': 'text/html; charset=utf-8'},
                content=b'<html><body>ok</body></html>',
            )
        if url == 'https://www.beijing.gov.cn/huge.pdf':
            return SimpleNamespace(
                status_code=200,
                headers={'content-type': 'application/pdf'},
                content=b'x' * (10 * 1024 * 1024 + 8),
            )
        return SimpleNamespace(status_code=403, headers={'content-type': 'text/html'}, content=b'Forbidden')

    res_ok = safe_fetch_url(
        'https://www.beijing.gov.cn/step1',
        resolver=resolver_ok,
        http_client_factory=lambda **kw: _FakeHttpClient(valid_then_large, recorded, **kw),
    )
    assert res_ok['ok'] is True
    assert res_ok['final_url'] == 'https://kw.beijing.gov.cn/doc.html'
    assert res_ok['ext'] == '.html'

    res_big = safe_fetch_url(
        'https://www.beijing.gov.cn/huge.pdf',
        resolver=resolver_ok,
        http_client_factory=lambda **kw: _FakeHttpClient(valid_then_large, recorded, **kw),
    )
    assert res_big['ok'] is False
    assert res_big['status'] == 'too_large'

    res_403 = safe_fetch_url(
        'https://www.beijing.gov.cn/blocked.html',
        resolver=resolver_ok,
        http_client_factory=lambda **kw: _FakeHttpClient(valid_then_large, recorded, **kw),
    )
    assert res_403['ok'] is False
    assert res_403['status'] == 'anti_bot'


def test_policy_fetcher_multiformat_scanned_pdf_antibot_and_metadata() -> None:
    # 1. 列表链接解析过滤外站/图片/分页，仅保留同源 gov.cn 政策详情链接
    list_html = '''
    <html><body>
      <a href="/zhengce/202612/t20261201_1001.html">关于开展2027年度北京市高新技术企业认定工作的通知</a>
      <a href="/zhengce/202612/attach.pdf">附件：2027年申报指南PDF</a>
      <a href="/images/banner.png">图片横幅</a>
      <a href="https://commercial.com/ad.html">商业链接</a>
      <a href="/zhengce/page2.html">下一页</a>
    </body></html>
    '''.encode('utf-8')
    links = extract_channel_links(
        list_html,
        'https://kw.beijing.gov.cn/zwgk/zcfg/',
        link_pattern=r'(t\d+_|/zhengce/|attach\.pdf)',
        limit=10,
    )
    urls = [item['url'] for item in links]
    assert 'https://kw.beijing.gov.cn/zhengce/202612/t20261201_1001.html' in urls
    assert 'https://kw.beijing.gov.cn/zhengce/202612/attach.pdf' in urls
    assert all('commercial.com' not in u and 'banner.png' not in u for u in urls)

    # 2. GB18030 HTML 正文与文号提取
    gb_html = (
        '<html><head><title>关于加快推进软件产业高质量发展的若干措施 - 首都之窗</title></head>'
        '<body><h1>关于加快推进软件产业高质量发展的若干措施</h1>'
        '<p>发文机关：北京市经济和信息化局 发布日期：2026-11-20</p>'
        '<p>京经信发〔2026〕18号。第一条 支持北京市软件和信息技术服务业企业加大研发投入，'
        '对符合条件的国家级高新技术企业和专精特新中小企业给予不超过500万元资金支持。申报截止：2027-06-30。</p>'
        '</body></html>'
    ).encode('gb18030')

    # 3. DOCX 与文本 PDF 与扫描件 PDF
    docx_bytes = _make_docx_bytes([
        '辽宁省科技厅关于开展2027年度科技型中小企业评价工作的通知',
        '辽科发〔2026〕9号，发布日期：2026年12月1日。',
        '第一条 在辽宁省及沈阳市行政区域内注册的软件和信息技术服务业企业，符合条件的可申请研发补贴与高新技术企业培育支持，申报截止：2027年5月15日。',
    ])
    pdf_bytes = _make_text_pdf_bytes([
        'Notice on 2027 National High-Tech Enterprise Filing and Subsidy Program.',
        'Document No: 2026-12. Applicable to software and cybersecurity enterprises.',
        'First article: Eligible enterprises may receive financial subsidy up to 3000000 RMB before 2027-08-31.',
    ])
    scanned_pdf = _make_scanned_pdf_bytes()
    antibot_html = '<html><body><script>window.location="/waf";</script>请开启 JavaScript 后继续访问</body></html>'.encode('utf-8')

    routes = {
        'https://kw.beijing.gov.cn/p1.html': SimpleNamespace(
            status_code=200, headers={'content-type': 'text/html; charset=gb18030'}, content=gb_html,
        ),
        'https://kjt.ln.gov.cn/p2.docx': SimpleNamespace(
            status_code=200,
            headers={'content-type': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'},
            content=docx_bytes,
        ),
        'https://www.most.gov.cn/p3.pdf': SimpleNamespace(
            status_code=200, headers={'content-type': 'application/pdf'}, content=pdf_bytes,
        ),
        'https://www.most.gov.cn/scan.pdf': SimpleNamespace(
            status_code=200, headers={'content-type': 'application/pdf'}, content=scanned_pdf,
        ),
        'https://www.beijing.gov.cn/waf.html': SimpleNamespace(
            status_code=200, headers={'content-type': 'text/html'}, content=antibot_html,
        ),
    }
    factory = lambda **kw: _FakeHttpClient(lambda u: routes[u], **kw)
    resolver = lambda h: ['114.114.114.114']

    r_html = fetch_and_extract_policy(
        'https://kw.beijing.gov.cn/p1.html',
        default_region_code='110000',
        default_region_name='北京市',
        resolver=resolver,
        http_client_factory=factory,
    )
    assert r_html['ok'] is True
    assert r_html['verification_status'] == 'verified'
    assert r_html['metadata']['document_no'] == '京经信发〔2026〕18号'
    assert r_html['metadata']['published_at'] == '2026-11-20'
    assert r_html['metadata']['deadline'] == '2027-06-30'

    r_docx = fetch_and_extract_policy(
        'https://kjt.ln.gov.cn/p2.docx',
        default_region_code='210000',
        default_region_name='辽宁省',
        resolver=resolver,
        http_client_factory=factory,
    )
    assert r_docx['ok'] is True
    assert r_docx['raw_ext'] == '.docx'
    assert r_docx['metadata']['document_no'] == '辽科发〔2026〕9号'

    r_pdf = fetch_and_extract_policy(
        'https://www.most.gov.cn/p3.pdf',
        default_region_code='000000',
        default_region_name='全国',
        resolver=resolver,
        http_client_factory=factory,
    )
    assert r_pdf['ok'] is True
    assert r_pdf['raw_ext'] == '.pdf'

    r_scan = fetch_and_extract_policy(
        'https://www.most.gov.cn/scan.pdf',
        resolver=resolver,
        http_client_factory=factory,
    )
    assert r_scan['ok'] is False
    assert r_scan['verification_status'] == 'parse_failed'
    assert 'scanned_pdf_unsupported' in (r_scan['verification_error'] or '')

    r_waf = fetch_and_extract_policy(
        'https://www.beijing.gov.cn/waf.html',
        resolver=resolver,
        http_client_factory=factory,
    )
    assert r_waf['ok'] is False
    assert r_waf['verification_status'] == 'anti_bot'

    # detect_anti_bot_or_empty 直接校验元数据空内容
    assert detect_anti_bot_or_empty(b'x', '   ', '.txt')[0] == 'parse_failed'
    meta = extract_policy_metadata(b'', '测试标题\n京财税〔2026〕3号', '.txt')
    assert meta['document_no'] == '京财税〔2026〕3号'


def test_migrate_c9_6_discovery_sqlite_idempotent_and_preserves_existing(tmp_path: Path) -> None:
    db_file = tmp_path / 'c9_6_mig.db'
    db_url = f'sqlite:///{db_file.as_posix()}'
    eng = create_engine(db_url)
    with eng.begin() as conn:
        conn.execute(text(
            'CREATE TABLE policy_sources ('
            'source_id VARCHAR(64) PRIMARY KEY, source_name VARCHAR(256) NOT NULL, '
            'source_type VARCHAR(64), publisher VARCHAR(256), source_url TEXT, '
            'access_mode VARCHAR(64), level VARCHAR(32), region_scope VARCHAR(64), '
            'owner VARCHAR(64), status VARCHAR(32), update_frequency VARCHAR(64), '
            'last_checked DATE, last_check_status VARCHAR(32), last_check_error TEXT, '
            'last_checked_at DATETIME, last_success_at DATETIME, notes TEXT, origin VARCHAR(32), '
            'created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)'
        ))
        conn.execute(text(
            "INSERT INTO policy_sources (source_id, source_name, status, notes, origin, created_at, updated_at) "
            "VALUES ('PI-SRC-EXIST', '既有来源不可改', 'active', 'keep-me', 'pi_export', "
            "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"
        ))
    eng.dispose()

    channels = load_discovery_channels()
    assert len(channels) >= 16
    regions = {c['region_code'] for c in channels}
    assert {'000000', '110000', '210000', '210100'}.issubset(regions)

    first = migrate_c9_6(db_url)
    assert first['channel_sources_created'] == len(channels)
    assert first['policy_discovery_runs_table_created'] is True
    assert first['policy_discovery_candidates_table_created'] is True

    second = migrate_c9_6(db_url)
    assert second['channel_sources_created'] == 0
    assert second['policy_discovery_runs_table_created'] is False
    assert second['policy_discovery_candidates_table_created'] is False

    eng2 = create_engine(db_url)
    with eng2.connect() as conn:
        keep_row = conn.execute(
            text("SELECT source_name, notes FROM policy_sources WHERE source_id = 'PI-SRC-EXIST'")
        ).fetchone()
        assert keep_row == ('既有来源不可改', 'keep-me')
    eng2.dispose()


def test_discovery_rbac_and_url_fetch_import_cache_cleanup(
    client,
    session_factory,
    admin_token,
    reviewer_token,
    reader_token,
    auth_headers,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_regions_and_industries(session_factory)
    storage_dir = tmp_path / 'storage'
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage_dir))

    # 1. 非管理员与未登录鉴权检查
    for ep in ('/api/sources/discovery/channels', '/api/sources/discovery/runs', '/api/sources/discovery/candidates'):
        assert client.get(ep).status_code == 401
        assert client.get(ep, headers=auth_headers(reader_token)).status_code == 403
        assert client.get(ep, headers=auth_headers(reviewer_token)).status_code == 403

    assert client.post('/api/policies/fetch-url', json={'url': 'https://kw.beijing.gov.cn/a.html'}).status_code == 401
    assert client.post(
        '/api/policies/fetch-url',
        json={'url': 'https://kw.beijing.gov.cn/a.html'},
        headers=auth_headers(reader_token),
    ).status_code == 403
    assert client.post(
        '/api/policies/fetch-url',
        json={'url': 'https://kw.beijing.gov.cn/a.html'},
        headers=auth_headers(reviewer_token),
    ).status_code == 403

    pdf_bytes = _make_text_pdf_bytes([
        'Beijing Municipal High-Tech Enterprise Special Fund Guidelines 2027.',
        'Document No: 2026-88. Software and information security companies are eligible.',
        'Article 1: Qualified Beijing software enterprises may apply for up to 2000000 RMB subsidy before 2027-09-30.',
    ])
    html_bytes = (
        '<html><head><title>关于开展2027年度沈阳市专精特新中小企业培育的通知</title></head>'
        '<body><h1>关于开展2027年度沈阳市专精特新中小企业培育的通知</h1>'
        '<p>发文机关：沈阳市工业和信息化局 发布日期：2026-12-05</p>'
        '<p>沈工信发〔2026〕22号。第一条 在沈阳市注册满一年的中小企业，研发经费占营收比例不低于3%的，'
        '优先纳入专精特新培育库并给予资金奖励，申报截止：2027-07-15。</p>'
        '</body></html>'
    ).encode('utf-8')
    scan_bytes = _make_scanned_pdf_bytes()

    routes = {
        'https://kw.beijing.gov.cn/new_policy.pdf': SimpleNamespace(
            status_code=200, headers={'content-type': 'application/pdf'}, content=pdf_bytes,
        ),
        'https://gxj.shenyang.gov.cn/sy_policy.html': SimpleNamespace(
            status_code=200, headers={'content-type': 'text/html; charset=utf-8'}, content=html_bytes,
        ),
        'https://www.most.gov.cn/scan_only.pdf': SimpleNamespace(
            status_code=200, headers={'content-type': 'application/pdf'}, content=scan_bytes,
        ),
    }
    _patch_offline_network(monkeypatch, routes)

    # 2. 扫描件 PDF 直抓拦截
    r_scan = client.post(
        '/api/policies/fetch-url',
        json={'url': 'https://www.most.gov.cn/scan_only.pdf', 'region_code': '000000', 'policy_type': '资质认定'},
        headers=auth_headers(admin_token),
    )
    assert r_scan.status_code == 200, r_scan.text
    scan_data = r_scan.json()
    assert scan_data['ok'] is False
    assert scan_data['verification_status'] == 'parse_failed'
    assert 'scanned_pdf_unsupported' in (scan_data['verification_error'] or '')

    # 3. 文本 PDF 单篇直抓预览 -> 写入 discovery_cache；确认入库后立即清理临时缓存并自动建官方域名来源
    r_fetch_pdf = client.post(
        '/api/policies/fetch-url',
        json={'url': 'https://kw.beijing.gov.cn/new_policy.pdf', 'region_code': '110000', 'policy_type': '财政补贴'},
        headers=auth_headers(admin_token),
    )
    assert r_fetch_pdf.status_code == 200, r_fetch_pdf.text
    fetch_data = r_fetch_pdf.json()
    assert fetch_data['ok'] is True
    assert fetch_data['dup_status'] == 'new'
    cid = fetch_data['candidate_id']
    cache_dir = storage_dir / 'discovery_cache'
    assert cache_dir.is_dir()
    assert list(cache_dir.glob(f'{cid}*'))

    # 严禁未授权或不存在 candidate_id 入库
    r_missing = client.post(
        '/api/policies/import-url',
        json={
            'candidate_id': '../etc/passwd',
            'title': '非法尝试',
            'region_code': '110000',
            'policy_type': '财政补贴',
        },
        headers=auth_headers(admin_token),
    )
    assert r_missing.status_code == 404

    r_import = client.post(
        '/api/policies/import-url',
        json={
            'candidate_id': cid,
            'title': '北京市2027年度高新技术企业专项资金指南',
            'region_code': '110000',
            'policy_type': '财政补贴',
            'industry_codes': ['I65'],
        },
        headers=auth_headers(admin_token),
    )
    assert r_import.status_code == 201, r_import.text
    imp_data = r_import.json()
    assert imp_data['clause_count'] >= 1
    assert imp_data['policy']['source_id'].startswith('SRC-GOV-')
    assert not list(cache_dir.glob(f'{cid}*'))

    # 4. 手工上传入口已支持文本型 .pdf：重复上传同一份 .pdf 命中 409 去重不覆盖；伪装 .pdf 命中 422 魔数校验
    r_manual_pdf = client.post(
        '/api/policies/import',
        data={
            'title': '手动传重复PDF应去重拦截',
            'source_id': imp_data['policy']['source_id'],
            'region_code': '110000',
            'policy_type': '财政补贴',
        },
        files={'file': ('manual.pdf', pdf_bytes, 'application/pdf')},
        headers=auth_headers(admin_token),
    )
    assert r_manual_pdf.status_code == 409
    assert r_manual_pdf.json()['detail']['code'] == 'duplicate_policy_file'

    r_fake_pdf = client.post(
        '/api/policies/import',
        data={
            'title': '手动传伪装PDF应魔数拦截',
            'source_id': imp_data['policy']['source_id'],
            'region_code': '110000',
            'policy_type': '财政补贴',
        },
        files={'file': ('fake.pdf', b'<html>not-a-pdf</html>', 'application/pdf')},
        headers=auth_headers(admin_token),
    )
    assert r_fake_pdf.status_code == 422
    assert r_fake_pdf.json()['detail']['code'] == 'invalid_file_magic'

    # 5. 重复抓取同一 URL 触发 duplicate_url 查重，不落地缓存
    r_dup = client.post(
        '/api/policies/fetch-url',
        json={'url': 'https://kw.beijing.gov.cn/new_policy.pdf'},
        headers=auth_headers(admin_token),
    )
    assert r_dup.status_code == 200
    assert r_dup.json()['dup_status'] == 'duplicate_url'
    assert r_dup.json()['duplicate_policy_id'] == imp_data['policy']['policy_id']

    # 6. 预览 HTML -> 批量/忽略测试 & 过期缓存清理
    r_fetch_html = client.post(
        '/api/policies/fetch-url',
        json={'url': 'https://gxj.shenyang.gov.cn/sy_policy.html', 'region_code': '210100', 'policy_type': '资质认定'},
        headers=auth_headers(admin_token),
    )
    assert r_fetch_html.status_code == 200
    html_cid = r_fetch_html.json()['candidate_id']
    assert list(cache_dir.glob(f'{html_cid}*'))

    r_ignore = client.post(
        f'/api/sources/discovery/candidates/{html_cid}/ignore',
        json={'status': 'ignored'},
        headers=auth_headers(admin_token),
    )
    assert r_ignore.status_code == 200
    assert r_ignore.json()['status'] == 'ignored'
    assert not list(cache_dir.glob(f'{html_cid}*'))


def test_channel_patrol_partial_failure_batch_import_and_stale_cache_cleanup(
    client,
    session_factory,
    admin_token,
    auth_headers,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_regions_and_industries(session_factory)
    storage_dir = tmp_path / 'storage'
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage_dir))

    list_html = '''
    <html><body>
      <a href="/zc/bj_2027.html">关于申报2027年北京市软件产业专项资助的通知</a>
      <a href="/zc/bj_waf.html">关于高企复审的补充通知（将被WAF拦截）</a>
    </body></html>
    '''.encode('utf-8')
    detail_ok_html = (
        '<html><head><title>关于申报2027年北京市软件产业专项资助的通知</title></head>'
        '<body><h1>关于申报2027年北京市软件产业专项资助的通知</h1>'
        '<p>发文机关：北京市科学技术委员会 发布日期：2026-12-08</p>'
        '<p>京科发〔2026〕31号。第一条 支持北京市软件和信息技术服务业重点企业开展核心技术攻关，'
        '单项补助最高不超过400万元人民币。申报截止：2027-10-31。</p>'
        '</body></html>'
    ).encode('utf-8')
    detail_dup_html = detail_ok_html

    routes = {
        'https://kw.beijing.gov.cn/list.html': SimpleNamespace(
            status_code=200, headers={'content-type': 'text/html; charset=utf-8'}, content=list_html,
        ),
        'https://kw.beijing.gov.cn/zc/bj_2027.html': SimpleNamespace(
            status_code=200, headers={'content-type': 'text/html; charset=utf-8'}, content=detail_ok_html,
        ),
        'https://kw.beijing.gov.cn/zc/bj_waf.html': SimpleNamespace(
            status_code=403, headers={'content-type': 'text/html'}, content=b'Access Denied',
        ),
        'https://kjt.ln.gov.cn/403list.html': SimpleNamespace(
            status_code=403, headers={'content-type': 'text/html'}, content=b'Forbidden',
        ),
        'https://kw.beijing.gov.cn/zc/bj_dup.html': SimpleNamespace(
            status_code=200, headers={'content-type': 'text/html; charset=utf-8'}, content=detail_dup_html,
        ),
    }
    _patch_offline_network(monkeypatch, routes)

    mock_channels = [
        {
            'channel_id': 'TEST-BJ',
            'source_id': 'DISC-SRC-BJ-TEST',
            'source_name': '北京模拟栏目',
            'channel_name': '北京模拟栏目',
            'publisher': '北京市科委',
            'region_code': '110000',
            'region_name': '北京市',
            'level': 'provincial',
            'default_policy_type': '研发创新',
            'list_url': 'https://kw.beijing.gov.cn/list.html',
            'link_pattern': r'/zc/',
            'enabled': True,
        },
        {
            'channel_id': 'TEST-LN-403',
            'source_id': 'DISC-SRC-LN-TEST',
            'source_name': '辽宁403模拟栏目',
            'channel_name': '辽宁403模拟栏目',
            'publisher': '辽宁省科技厅',
            'region_code': '210000',
            'region_name': '辽宁省',
            'level': 'provincial',
            'default_policy_type': '产业扶持',
            'list_url': 'https://kjt.ln.gov.cn/403list.html',
            'link_pattern': r'/zc/',
            'enabled': True,
        },
    ]
    monkeypatch.setattr('backend.services.policy_discovery.load_discovery_channels', lambda: mock_channels)

    # 1. 执行双栏目巡检：一个部分成功 + 一个 403 -> partial_failed，alerts_json 非空，不阻断整批
    r_patrol = client.post(
        '/api/sources/discovery/patrol',
        json={'limit_per_channel': 5},
        headers=auth_headers(admin_token),
    )
    assert r_patrol.status_code == 200, r_patrol.text
    patrol = r_patrol.json()
    assert patrol['run']['status'] == 'partial_failed'
    assert patrol['run']['new_candidates_count'] == 1
    assert patrol['run']['error_count'] >= 2
    assert len(patrol['run']['alerts']) >= 2
    pending_cands = [c for c in patrol['candidates'] if c['status'] == 'pending']
    rejected_cands = [c for c in patrol['candidates'] if c['status'] == 'rejected']
    assert len(pending_cands) == 1
    assert len(rejected_cands) == 1
    assert rejected_cands[0]['verification_status'] == 'anti_bot'
    cand_id = pending_cands[0]['candidate_id']

    # 2. 候选池列表与巡检记录查询
    r_cands = client.get(
        '/api/sources/discovery/candidates?status=pending&region_code=110000',
        headers=auth_headers(admin_token),
    )
    assert r_cands.status_code == 200
    assert r_cands.json()['total'] == 1

    r_runs = client.get('/api/sources/discovery/runs', headers=auth_headers(admin_token))
    assert r_runs.status_code == 200
    assert r_runs.json()['total'] >= 1

    # 3. 抓取同内容不同 URL 的候选，再用 batch-import 同时入库，第二条触发 duplicate_sha256 并自动清理缓存
    r_dup_fetch = client.post(
        '/api/policies/fetch-url',
        json={'url': 'https://kw.beijing.gov.cn/zc/bj_dup.html', 'region_code': '110000', 'policy_type': '研发创新'},
        headers=auth_headers(admin_token),
    )
    assert r_dup_fetch.status_code == 200
    dup_cid = r_dup_fetch.json()['candidate_id']

    r_batch = client.post(
        '/api/sources/discovery/candidates/batch-import',
        json={
            'items': [
                {'candidate_id': cand_id, 'region_code': '110000', 'policy_type': '研发创新', 'industry_codes': ['I65']},
                {'candidate_id': dup_cid, 'region_code': '110000', 'policy_type': '研发创新', 'industry_codes': ['I65']},
            ],
        },
        headers=auth_headers(admin_token),
    )
    assert r_batch.status_code == 200, r_batch.text
    batch = r_batch.json()
    assert batch['imported_count'] == 1
    assert batch['duplicate_count'] == 1
    assert batch['error_count'] == 0
    cache_dir = storage_dir / 'discovery_cache'
    assert not list(cache_dir.glob('*.html'))

    # 4. 验证清理 >7 天非 pending 残留文件 & 离线打包脚本黑名单包含 discovery_cache
    stale_file = cache_dir / 'DCAND-OLD.html'
    cache_dir.mkdir(parents=True, exist_ok=True)
    stale_file.write_text('stale', encoding='utf-8')
    with session_factory() as session:
        old_dt = m._utc_now() - timedelta(days=9)
        session.add(m.PolicyDiscoveryCandidate(
            candidate_id='DCAND-OLD',
            run_id=patrol['run']['run_id'],
            discovery_mode='channel_patrol',
            source_url='https://kw.beijing.gov.cn/old.html',
            verification_status='verified',
            dup_status='new',
            storage_temp_key='discovery_cache/DCAND-OLD.html',
            status='ignored',
            created_at=old_dt,
            updated_at=old_dt,
        ))
        session.commit()
        cleaned = cleanup_stale_discovery_cache(session, days=7)
        session.commit()
    assert cleaned >= 1
    assert not stale_file.exists()
    assert 'discovery_cache' in _FORBIDDEN_PARTS

    # 5. channels 列表与 sync_discovery_channel_sources 幂等
    r_ch = client.get('/api/sources/discovery/channels', headers=auth_headers(admin_token))
    assert r_ch.status_code == 200
    assert r_ch.json()['total'] == 2
    with session_factory() as session:
        sync2 = sync_discovery_channel_sources(session, channels=mock_channels)
        assert sync2['created'] == 0
