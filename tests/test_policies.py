# -*- coding: utf-8 -*-
"""C3 · 政策库多维检索、手动保底导入（含 C5 检查 11 回读）、SHA256 去重与权限测试。"""
from __future__ import annotations

import io
from pathlib import Path

from docx import Document
import pytest

from backend import models as m
from core.citation_gate import INTERPRETATION_SECTIONS, validate_citations


def _seed_c3_world(client, session_factory, admin_token, reviewer_token, reader_token, auth_headers, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    storage = tmp_path / 'c3_storage'
    storage.mkdir(parents=True)
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage))
    monkeypatch.setenv('PI_DATA_ROOT', str(tmp_path / 'no_data'))

    with session_factory() as s:
        s.merge(m.Region(region_code='000000', region_name='全国', level='national'))
        s.merge(m.Region(region_code='110000', region_name='北京市', parent_code='000000', level='provincial'))
        s.merge(m.Industry(industry_code='I', industry_name='信息传输', is_selectable=False))
        s.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', parent_code='I', is_selectable=True))
        s.merge(m.PolicySource(
            source_id='SRC-BJ-GOV', source_name='北京市政府门户', publisher='北京市人民政府',
            source_url='https://www.beijing.gov.cn/', access_mode='manual_import',
            level='provincial', region_scope='北京市', status='active', origin='ledger',
        ))
        s.merge(m.PolicySource(
            source_id='SRC-DIS', source_name='已停用测试渠道', publisher='某厅',
            source_url='https://www.gov.cn/disabled', access_mode='manual_import',
            level='national', region_scope='全国', status='disabled', origin='ledger',
        ))
        s.flush()
        s.merge(m.Policy(
            policy_id='POL-EXIST-FT', title='北京市人工智能算力支持政策', issuer='市经信局',
            document_no='京经信发〔2026〕10号', policy_type='财政补贴', source_id='SRC-BJ-GOV',
            region_code='110000', region_name='北京市', status='active',
            source_url='https://www.beijing.gov.cn/ai-compute',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text='第一条 支持人工智能企业算力补贴，最高支持金额100万元。',
            raw_text_available=True, raw_text_sha256='0' * 64,
        ))
        s.merge(m.Policy(
            policy_id='POL-EXIST-LINK', title='历史外链政策通知', issuer='某局',
            policy_type='资质认定', source_id='SRC-BJ-GOV',
            region_code='110000', region_name='北京市', status='closed',
            source_url='https://www.beijing.gov.cn/link-only-demo',
            content_status='link_only', body_status_label='正文待补充（仅外链）',
            auto_interpretation_enabled=False, raw_text=None, raw_text_available=False,
        ))
        s.flush()
        s.merge(m.PolicyIndustry(policy_id='POL-EXIST-FT', industry_code='I65', industry_name='软件和信息技术服务业'))
        s.commit()

    ah = auth_headers(admin_token)
    rh = auth_headers(reviewer_token)
    uh = auth_headers(reader_token)

    ent = client.post('/api/enterprises', json={'name': '北京双湃智安'}, headers=ah).json()
    client.post(f"/api/enterprises/{ent['id']}/activate", headers=ah)
    client.post(
        f"/api/enterprises/{ent['id']}/profile/confirm",
        json={'region_code': '110000', 'industry_code': 'I65'},
        headers=ah,
    )
    with session_factory() as s:
        prof_id = s.query(m.EnterpriseProfile).filter_by(enterprise_id=ent['id']).first().id
    return ah, rh, uh, ent['id'], prof_id


def _make_docx_bytes(lines: list[str]) -> bytes:
    doc = Document()
    for ln in lines:
        doc.add_paragraph(ln)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_policies_search_facets_versions_and_rbac(
    client, session_factory, admin_token, reviewer_token, reader_token, auth_headers, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ah, rh, uh, _ent_id, _prof_id = _seed_c3_world(
        client, session_factory, admin_token, reviewer_token, reader_token, auth_headers, tmp_path, monkeypatch,
    )

    # 路由顺序确认：/api/policies/facets 未被 /{policy_id} 吞掉
    facets = client.get('/api/policies/facets', headers=uh)
    assert facets.status_code == 200
    assert any(r['code'] == '110000' for r in facets.json()['regions'])

    # 组合筛选与 link_only 标记
    all_res = client.get('/api/policies', headers=uh).json()
    assert all_res['total'] == 2
    assert all_res['counts']['full_text_count'] == 1
    assert all_res['counts']['link_only_count'] == 1

    lo = client.get('/api/policies?content_status=link_only', headers=uh).json()
    assert lo['total'] == 1
    assert lo['items'][0]['body_status_label'] == '正文待补充（仅外链）'
    assert lo['items'][0]['auto_interpretation_enabled'] is False

    ft = client.get('/api/policies?keyword=算力&industry_code=I65&source_id=SRC-BJ-GOV', headers=uh).json()
    assert ft['total'] == 1
    assert ft['items'][0]['policy_id'] == 'POL-EXIST-FT'

    # tenant_id 注入拦截
    assert client.get('/api/policies?tenant_id=2', headers=uh).status_code == 422
    assert client.get('/api/policies/facets?tenant_id=2', headers=uh).status_code == 422

    # 版本与附件详情
    vers = client.get('/api/policies/POL-EXIST-FT/versions', headers=uh)
    assert vers.status_code == 200
    assert vers.json()['source']['source_name'] == '北京市政府门户'

    # 非 admin（reader/reviewer）禁止导入与改状态
    for hdr in (rh, uh):
        imp_forb = client.post(
            '/api/policies/import',
            json={
                'title': '越权测试', 'source_id': 'SRC-BJ-GOV', 'region_code': '110000',
                'policy_type': '财政补贴', 'raw_text': '这是一段长度超过二十个字的测试政策正文内容。',
            },
            headers=hdr,
        )
        assert imp_forb.status_code == 403
        assert imp_forb.json()['detail']['code'] == 'admin_required'

        st_forb = client.patch('/api/policies/POL-EXIST-FT/status', json={'status': 'closed'}, headers=hdr)
        assert st_forb.status_code == 403
        assert st_forb.json()['detail']['code'] == 'admin_required'


def test_manual_import_formats_dedup_check11_and_status_guard(
    client, session_factory, admin_token, reviewer_token, reader_token, auth_headers, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ah, _rh, _uh, _ent_id, prof_id = _seed_c3_world(
        client, session_factory, admin_token, reviewer_token, reader_token, auth_headers, tmp_path, monkeypatch,
    )

    # 1) 合法文本型 .pdf 导入通过（201）；伪造 .pdf 魔数拦截（422 invalid_file_magic）；无文本层 PDF 给扫描件提示
    import pymupdf

    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page()
    page.insert_text(
        (72, 72),
        'Article 1 Beijing software and cybersecurity enterprise R&D subsidy notice 2026.',
        fontsize=12,
    )
    valid_pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    pdf_ok = client.post(
        '/api/policies/import',
        data={'title': '合法文本型PDF政策', 'source_id': 'SRC-BJ-GOV', 'region_code': '110000', 'policy_type': '财政补贴'},
        files={'file': ('policy.pdf', valid_pdf_bytes, 'application/pdf')},
        headers=ah,
    )
    assert pdf_ok.status_code == 201, pdf_ok.text
    assert pdf_ok.json()['clause_count'] >= 1

    fake_pdf = client.post(
        '/api/policies/import',
        data={'title': '伪装PDF测试', 'source_id': 'SRC-BJ-GOV', 'region_code': '110000', 'policy_type': '财政补贴'},
        files={'file': ('fake.pdf', b'<html><body>not a pdf</body></html>', 'application/pdf')},
        headers=ah,
    )
    assert fake_pdf.status_code == 422
    assert fake_pdf.json()['detail']['code'] == 'invalid_file_magic'

    blank_doc = pymupdf.open()
    blank_doc.new_page()
    blank_pdf_bytes = blank_doc.tobytes()
    blank_doc.close()
    blank_res = client.post(
        '/api/policies/import',
        data={'title': '纯图片空白PDF测试', 'source_id': 'SRC-BJ-GOV', 'region_code': '110000', 'policy_type': '财政补贴'},
        files={'file': ('scan.pdf', blank_pdf_bytes, 'application/pdf')},
        headers=ah,
    )
    assert blank_res.status_code == 422
    assert blank_res.json()['detail']['code'] == 'extracted_text_too_short'
    assert '纯图片扫描件' in blank_res.json()['detail']['message']

    # 2) 超 10 MB 文本不再触发 413 file_too_large 硬拦截
    big_bytes = ('第一条 北京市科技专项超长政策正文。\n' + 'A' * (10 * 1024 * 1024 + 64)).encode('utf-8')
    big_res = client.post(
        '/api/policies/import',
        data={'title': '超10MB大文件放行测试', 'source_id': 'SRC-BJ-GOV', 'region_code': '110000', 'policy_type': '财政补贴'},
        files={'file': ('big.txt', big_bytes, 'text/plain')},
        headers=ah,
    )
    assert big_res.status_code == 201, big_res.text

    # 3) 停用来源拒绝 -> 409 source_disabled
    dis_res = client.post(
        '/api/policies/import',
        json={
            'title': '停用渠道测试', 'source_id': 'SRC-DIS', 'region_code': '110000',
            'policy_type': '财政补贴', 'raw_text': '第一条 这是一段长度超过二十个字的停用渠道测试政策正文。',
        },
        headers=ah,
    )
    assert dis_res.status_code == 409
    assert dis_res.json()['detail']['code'] == 'source_disabled'

    # 4) 短正文拒绝 -> 422 extracted_text_too_short
    short_res = client.post(
        '/api/policies/import',
        json={
            'title': '短文本', 'source_id': 'SRC-BJ-GOV', 'region_code': '110000',
            'policy_type': '财政补贴', 'raw_text': '太短了',
        },
        headers=ah,
    )
    assert short_res.status_code == 422
    assert short_res.json()['detail']['code'] == 'extracted_text_too_short'

    # 5) 上传 HTML -> 201 + 重复 SHA -> 409 + 直接过 C5 citation_gate 检查 11–15
    html_bytes = (
        '<html><body><h1>北京市网络安全创新扶持办法</h1>'
        '<p>第一条 面向本市注册的软件和信息技术服务业企业给予资助。</p>'
        '<p>第二条 申报单位须保持良好合规记录并按官方通知要求提交材料。</p></body></html>'
    ).encode('utf-8')
    imp_html = client.post(
        '/api/policies/import',
        data={
            'title': '北京市网络安全创新扶持办法',
            'source_id': 'SRC-BJ-GOV',
            'region_code': '110000',
            'policy_type': '财政补贴',
            'industry_codes': 'I65',
            'source_url': 'https://www.beijing.gov.cn/cyber-innovation-2026',
        },
        files={'file': ('cyber.html', html_bytes, 'text/html')},
        headers=ah,
    )
    assert imp_html.status_code == 201, imp_html.text
    html_pid = imp_html.json()['policy']['policy_id']
    assert imp_html.json()['clause_count'] >= 2

    dup_html = client.post(
        '/api/policies/import',
        data={'title': '重复上传测试', 'source_id': 'SRC-BJ-GOV', 'region_code': '110000', 'policy_type': '财政补贴'},
        files={'file': ('cyber.html', html_bytes, 'text/html')},
        headers=ah,
    )
    assert dup_html.status_code == 409
    assert dup_html.json()['detail']['code'] == 'duplicate_policy_file'

    # 6) 上传 DOCX 与粘贴正文
    docx_bytes = _make_docx_bytes([
        '第一条 北京市支持工业互联网与数据安全核心技术攻关。',
        '第二条 申报企业须具备自主知识产权并按年度通知办理。',
    ])
    imp_docx = client.post(
        '/api/policies/import',
        data={'title': '数据安全攻关专项通知', 'source_id': 'SRC-BJ-GOV', 'region_code': '110000', 'policy_type': '研发创新'},
        files={'file': ('ds.docx', docx_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
        headers=ah,
    )
    assert imp_docx.status_code == 201, imp_docx.text
    docx_pid = imp_docx.json()['policy']['policy_id']

    imp_txt = client.post(
        '/api/policies/import',
        json={
            'title': '软件企业人才扶持细则',
            'source_id': 'SRC-BJ-GOV',
            'region_code': '110000',
            'policy_type': '人才支持',
            'raw_text': '第一条 对重点软件和信息技术服务业企业骨干人才给予配套支持。\n第二条 按官方年度申报指南执行。',
        },
        headers=ah,
    )
    assert imp_txt.status_code == 201, imp_txt.text
    txt_pid = imp_txt.json()['policy']['policy_id']

    # 7) 全部三种 manual_import 文件（.html/.docx/.txt）直接通过 C5 检查 11–15
    with session_factory() as s:
        tid = s.query(m.Tenant).filter_by(code='policyguard').first().id
        for check_pid in (html_pid, docx_pid, txt_pid):
            cl = s.query(m.PolicyClause).filter_by(policy_id=check_pid).order_by(m.PolicyClause.seq.asc()).first()
            assert cl is not None
            payload = {
                'policy_id': check_pid,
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
            assert gate['publishable'] is True, (check_pid, gate['errors'])
            assert gate['errors'] == []

    # 8) PATCH 状态与版本链维护：禁止改 content_status / auto_interpretation_enabled
    for bad_body in (
        {'content_status': 'full_text'},
        {'auto_interpretation_enabled': True},
    ):
        forb = client.patch(f'/api/policies/POL-EXIST-LINK/status', json=bad_body, headers=ah)
        assert forb.status_code == 422
        assert forb.json()['detail']['code'] == 'field_not_allowed'

    # 防自环
    self_ref = client.patch(f'/api/policies/{html_pid}/status', json={'revision_of': html_pid}, headers=ah)
    assert self_ref.status_code == 422

    # 正常改 superseded + 绑定 revision_of，正文不被篡改
    with session_factory() as s:
        orig_text = s.get(m.Policy, html_pid).raw_text
    ok_st = client.patch(
        f'/api/policies/{html_pid}/status',
        json={'status': 'superseded', 'revision_of': 'POL-EXIST-FT'},
        headers=ah,
    )
    assert ok_st.status_code == 200
    assert ok_st.json()['status'] == 'superseded'
    assert ok_st.json()['revision_of'] == 'POL-EXIST-FT'
    with session_factory() as s:
        assert s.get(m.Policy, html_pid).raw_text == orig_text


def test_c3_modules_have_no_print_or_demo_tenant() -> None:
    targets = [
        Path('core/source_guard.py'),
        Path('backend/services/policy.py'),
        Path('backend/services/source.py'),
        Path('backend/routers/policies.py'),
        Path('backend/routers/sources.py'),
    ]
    for p in targets:
        text = p.read_text(encoding='utf-8')
        assert 'print(' not in text, f'{p} contains print('
        assert 'DEMO_TENANT' not in text, f'{p} contains DEMO_TENANT'
