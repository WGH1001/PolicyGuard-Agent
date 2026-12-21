# -*- coding: utf-8 -*-
"""C9.11 · 政策问答体验重构、多附件沙盒、温和逐条引文过滤与撤回重生成专项单测（100% 离线）。"""
from __future__ import annotations

import io
import json
from pathlib import Path
import threading
from types import SimpleNamespace
import zipfile

import pytest
from sqlalchemy import create_engine, inspect

from backend import models as m
from backend.schemas import QaAskIn, QaAskStreamIn
from backend.services.enterprise import EnterpriseServiceError
from backend.services.qa import (
    _StreamDelimiterFilter,
    _load_qa_history,
    ask_policy_qa,
    ask_policy_qa_stream,
    classify_question,
)
from core.llm_gateway import LLMResponse
from core.text_normalize import extract_text_legacy, sha256_bytes, sha256_text
from scripts.init_prod import run_init_prod
from scripts.migrate_c9_11_qa_attachments import migrate as migrate_c9_11
from scripts.package_offline_bundle import build_offline_bundle

ROOT = Path(__file__).resolve().parents[1]


def _make_minimal_docx_bytes(text: str) -> bytes:
    """构造最小合法 .docx 压缩包（含 PK 魔数与 word/document.xml），供离线测试。"""
    from docx import Document

    buf = io.BytesIO()
    doc = Document()
    doc.add_paragraph(text)
    doc.save(buf)
    return buf.getvalue()


def _make_minimal_pdf_bytes(text: str) -> bytes:
    """使用 pymupdf 构造最小文本型 .pdf 字节（含 %PDF- 魔数）。"""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    raw = doc.tobytes()
    doc.close()
    return raw


def _seed_c9_11_env(session_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    storage = tmp_path / 'c9_11_storage'
    storage.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage))
    monkeypatch.setenv('PI_DATA_ROOT', str(tmp_path / 'no_data'))

    with session_factory() as s:
        adm = s.query(m.User).filter_by(username='admin').first()
        tid = int(adm.tenant_id)
        uid = int(adm.id)

        other_tenant = s.query(m.Tenant).filter_by(code='tenant-c911-other').first()
        if other_tenant is None:
            other_tenant = m.Tenant(code='tenant-c911-other', name='C911隔离租户', is_active=True)
            s.add(other_tenant)
            s.flush()

        s.merge(m.Region(region_code='000000', region_name='全国', level='national'))
        s.merge(m.Region(region_code='110000', region_name='北京市', parent_code='000000', level='provincial'))
        s.merge(m.Industry(industry_code='I', industry_name='信息传输', is_selectable=False))
        s.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', parent_code='I', is_selectable=True))
        s.flush()

        def _add_pol(pid: str, title: str, clauses: list[str], *, status: str = 'active') -> list[dict]:
            full_text = '\n'.join(clauses)
            rel_key = f'policies/{pid}/body.txt'
            fp = storage / rel_key
            fp.parent.mkdir(parents=True, exist_ok=True)
            raw = full_text.encode('utf-8')
            fp.write_bytes(raw)
            fsha = sha256_bytes(raw)
            ext = extract_text_legacy(raw, '.txt')
            s.merge(m.Policy(
                policy_id=pid,
                title=title,
                issuer='主管部门',
                policy_type='资质认定',
                region_code='110000',
                region_name='北京市',
                status=status,
                source_url=f'https://www.beijing.gov.cn/{pid.lower()}',
                content_status='full_text',
                auto_interpretation_enabled=True,
                raw_text=ext,
                raw_text_available=True,
                raw_text_sha256=sha256_text(ext),
            ))
            s.flush()
            fid = f'F-{pid}'
            s.merge(m.PolicyFile(
                file_id=fid,
                policy_id=pid,
                role='body',
                storage_key=rel_key,
                sha256=fsha,
                extracted_sha256=fsha,
                extracted_text=ext,
                mime_type='text/plain',
                parse_status='parsed',
                origin='legacy',
                source_url=f'https://www.beijing.gov.cn/{pid.lower()}-file',
            ))
            s.flush()
            info: list[dict] = []
            offset = 0
            for idx, cl_txt in enumerate(clauses, start=1):
                start = ext.index(cl_txt, offset)
                end = start + len(cl_txt)
                offset = end
                cid = f'CL-{pid}-{idx}'
                s.merge(m.PolicyClause(
                    clause_id=cid,
                    policy_id=pid,
                    file_id=fid,
                    seq=idx,
                    clause_no=f'第{idx}条',
                    char_start=start,
                    char_end=end,
                    text=cl_txt,
                    source_sha256=fsha,
                ))
                info.append({'policy_id': pid, 'clause_id': cid, 'start': start, 'end': end, 'quote': cl_txt})
            return info

        hitech_cls = _add_pol(
            'POL-C911-HITECH',
            '北京市高新技术企业认定指南',
            [f'第{i}条 高新技术企业认定要求：第{i}项标准强调研发投入与核心自主知识产权。' for i in range(1, 11)],
        )
        sme_cls = _add_pol(
            'POL-C911-SME',
            '专精特新小巨人培育办法',
            ['第一条 专精特新小巨人企业须聚焦主导产品细分市场并具备持续创新能力。'],
        )
        s.merge(m.Policy(
            policy_id='POL-C911-LINK',
            title='仅外链通知',
            issuer='某部门',
            policy_type='资质认定',
            region_code='110000',
            region_name='北京市',
            status='active',
            source_url='https://www.beijing.gov.cn/c911-link',
            content_status='link_only',
            body_status_label='正文待补充（仅外链）',
            auto_interpretation_enabled=False,
            raw_text=None,
            raw_text_available=False,
        ))
        s.commit()

    return {
        'storage': storage,
        'tenant_id': tid,
        'other_tenant_id': int(other_tenant.id),
        'user_id': uid,
        'hitech_cls': hitech_cls,
        'sme_cls': sme_cls,
    }


class _CapturingStreamLlm:
    def __init__(self, deltas: list[str]):
        self.deltas = list(deltas)
        self.seen_messages: list[list[dict]] = []
        self.closed = False

    def chat_stream(self, messages, *, model_tier='flagship', reasoning_effort=None):
        self.seen_messages.append(messages)
        try:
            for d in self.deltas:
                yield {'type': 'delta', 'text': d}
            yield {
                'type': 'final',
                'response': LLMResponse(
                    content=''.join(self.deltas),
                    model='mock-c911-stream',
                    prompt_tokens=60,
                    completion_tokens=30,
                ),
            }
        finally:
            self.closed = True


def test_c9_11_greeting_general_qualification_without_confirmed_profile(
    session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    meta = _seed_c9_11_env(session_factory, tmp_path, monkeypatch)
    tid = meta['tenant_id']
    monkeypatch.delenv('PRIVATE_API_KEY', raising=False)

    # 分类器覆盖 greeting_guide 与 qualification_analysis
    assert classify_question('你好') == 'greeting_guide'
    assert classify_question('你能做什么？') == 'greeting_guide'
    assert classify_question('你好，高新技术企业认定的研发费用占比是多少？') == 'policy_fact'
    assert classify_question('我司符合专精特新小巨人吗？') == 'qualification_analysis'

    with session_factory() as s:
        # 故意不建/不确认任何企业画像，验证全局会话绝不因无确认画像抛 404/409
        for q_txt in ('你好', '今天火星气候怎样？', '我司符合专精特新小巨人吗？'):
            with pytest.raises(EnterpriseServiceError) as exc:
                ask_policy_qa(s, tid, q_txt, policy_id=None)
            assert exc.value.status_code == 503
            assert exc.value.code == 'llm_not_configured'
        assert s.query(m.LlmUsageLog).count() == 0

        # 接入 Mock LLM：三类问题在无确认画像下均流畅作答、不拒答
        greet_llm = SimpleNamespace(chat=lambda *_a, **_kw: SimpleNamespace(content='你好！我是策衡政策问答助手，欢迎提问。'))
        r_greet = ask_policy_qa(s, tid, '你好', policy_id=None, llm_client=greet_llm)
        assert r_greet['question_type'] == 'greeting_guide'
        assert r_greet['refused'] is False
        assert r_greet['citations'] == []

        gen_llm = SimpleNamespace(chat=lambda *_a, **_kw: SimpleNamespace(content='库内暂无直接命中条款，建议提供具体政策名称。'))
        r_gen = ask_policy_qa(s, tid, '如何规划企业年度科技项目路线？', policy_id=None, llm_client=gen_llm)
        assert r_gen['question_type'] == 'general_policy_qa'
        assert r_gen['refused'] is False
        assert r_gen['citations'] == []

        sme = meta['sme_cls'][0]
        qual_llm = SimpleNamespace(
            chat=lambda *_a, **_kw: SimpleNamespace(
                content=json.dumps({
                    'answer': '硬性条件：需聚焦主导产品细分市场并具备持续创新能力。',
                    'citations': [{
                        'clause_id': sme['clause_id'],
                        'char_start': sme['start'],
                        'char_end': sme['end'],
                        'quote': sme['quote'],
                    }],
                }, ensure_ascii=False)
            )
        )
        r_qual = ask_policy_qa(s, tid, '我司符合专精特新小巨人吗？', policy_id=None, llm_client=qual_llm)
        assert r_qual['question_type'] == 'qualification_analysis'
        assert r_qual['refused'] is False
        assert '不构成' in (r_qual['answer'] or '')
        assert len(r_qual['citations']) == 1

        # link_only 底线仍严格 409 拦截
        with pytest.raises(EnterpriseServiceError) as exc_link:
            ask_policy_qa(s, tid, '这份外链政策讲了什么？', policy_id='POL-C911-LINK', llm_client=gen_llm)
        assert exc_link.value.status_code == 409
        s.commit()


def test_c9_11_multilevel_fallbacks_and_gentle_per_citation_filter(
    session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    meta = _seed_c9_11_env(session_factory, tmp_path, monkeypatch)
    tid = meta['tenant_id']
    hitech = meta['hitech_cls']
    sme = meta['sme_cls'][0]

    with session_factory() as s:
        # 1) 单政策总览兜底：问概括性问题无关键词命中，仍抽取前 8 条核心条款入 prompt
        seen_overview: list = []

        def _overview_chat(msgs, **_kw):
            seen_overview.append(msgs)
            return SimpleNamespace(content='这份通知主要明确了高新技术企业认定的核心投入与知识产权标准。')

        res_ov = ask_policy_qa(
            s, tid, '这份通知主要讲了什么？', policy_id='POL-C911-HITECH',
            llm_client=SimpleNamespace(chat=_overview_chat),
        )
        assert res_ov['refused'] is False
        prompt_blob = json.dumps(seen_overview[0], ensure_ascii=False)
        assert '第1条' in prompt_blob and '第8条' in prompt_blob
        assert '第9条' not in prompt_blob

        # 2) 单政策跨库兜底：在高企会话里问专精特新，自动跨库检索并放行专精特新真实引文
        cross_llm = SimpleNamespace(
            chat=lambda *_a, **_kw: SimpleNamespace(
                content=json.dumps({
                    'answer': '该问题命中《专精特新小巨人培育办法》：需聚焦主导产品细分市场。',
                    'citations': [{
                        'clause_id': sme['clause_id'],
                        'char_start': sme['start'],
                        'char_end': sme['end'],
                        'quote': sme['quote'],
                    }],
                }, ensure_ascii=False)
            )
        )
        res_cross = ask_policy_qa(
            s, tid, '专精特新小巨人主导产品细分市场要求是什么？',
            policy_id='POL-C911-HITECH',
            llm_client=cross_llm,
        )
        assert res_cross['refused'] is False
        assert len(res_cross['citations']) == 1
        assert res_cross['citations'][0]['policy_id'] == 'POL-C911-SME'

        # 3) 版本对比无旧版时优雅降级（不拒答 + 含未收录提示）
        ver_llm = SimpleNamespace(chat=lambda *_a, **_kw: SimpleNamespace(content='现行高企办法重点考核研发投入与知识产权。'))
        res_ver = ask_policy_qa(
            s, tid, '这个政策的新旧版本有什么变化？',
            policy_id='POL-C911-HITECH',
            llm_client=ver_llm,
        )
        assert res_ver['question_type'] == 'version_comparison'
        assert res_ver['refused'] is False
        assert '暂未收录' in (res_ver['answer'] or '')

        # 4) 非破坏性逐条引文过滤：1 真 + 1 假 -> 保留真引文、剔除假引文、保留正文、写 qa_citation_filtered
        c1 = hitech[0]
        mixed_stream = _CapturingStreamLlm([
            '高新技术企业认定重点关注研发投入与自主知识产权。',
            '\n---CITATIONS_JSON---\n',
            json.dumps({
                'citations': [
                    {'clause_id': c1['clause_id'], 'char_start': c1['start'], 'char_end': c1['end'], 'quote': c1['quote']},
                    {'clause_id': 'CL-FABRICATED-999', 'char_start': 0, 'char_end': 4, 'quote': '编造条文'},
                ],
            }, ensure_ascii=False),
        ])
        evts = list(ask_policy_qa_stream(
            s, tid, '高新技术企业研发投入要求是什么？',
            policy_id='POL-C911-HITECH',
            llm_client=mixed_stream,
        ))
        done_mixed = evts[-1]['data']
        assert done_mixed['refused'] is False
        assert '高新技术企业认定重点关注研发投入' in done_mixed['answer']
        assert len(done_mixed['citations']) == 1
        assert done_mixed['citations'][0]['clause_id'] == c1['clause_id']
        assert s.query(m.AuditLog).filter_by(action='qa_citation_filtered').count() >= 1

        # 5) 流式未输出分隔符 & 尾部残缺 JSON 均保留完整正文不报错
        no_delim_stream = _CapturingStreamLlm(['纯自然语言流式回答，结尾完整无丢失！'])
        evts_nd = list(ask_policy_qa_stream(
            s, tid, '你好', policy_id=None, llm_client=no_delim_stream,
        ))
        delta_txt = ''.join(e['data']['text'] for e in evts_nd if e['event'] == 'delta')
        assert delta_txt == '纯自然语言流式回答，结尾完整无丢失！'
        assert evts_nd[-1]['data']['answer'] == '纯自然语言流式回答，结尾完整无丢失！'
        assert evts_nd[-1]['data']['citations'] == []

        broken_json_stream = _CapturingStreamLlm([
            '根据原文说明核心标准。',
            '\n---CITATIONS_JSON---\n{"citations":[{"clause_id":"CL-BROKEN',
        ])
        evts_bj = list(ask_policy_qa_stream(
            s, tid, '高新技术企业研发投入要求是什么？',
            policy_id='POL-C911-HITECH',
            llm_client=broken_json_stream,
        ))
        assert evts_bj[-1]['data']['refused'] is False
        assert evts_bj[-1]['data']['answer'] == '根据原文说明核心标准。'
        assert evts_bj[-1]['data']['citations'] == []

        # _StreamDelimiterFilter.flush 刷出尾缓冲
        f = _StreamDelimiterFilter()
        out_part = f.feed('简短结尾') + f.flush()
        assert out_part == '简短结尾'
        s.commit()


def test_c9_11_history_sliding_budget_and_no_5_turn_cap(
    session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    meta = _seed_c9_11_env(session_factory, tmp_path, monkeypatch)
    tid = meta['tenant_id']

    assert QaAskIn(question='测试', history_turns=10).history_turns == 10
    assert QaAskStreamIn(question='测试', history_turns=None).history_turns is None

    with session_factory() as s:
        for i in range(1, 13):
            s.add(m.QaRecord(
                tenant_id=tid,
                policy_id=None,
                question=f'问题-{i:02d}-' + ('问' * 200),
                question_type='policy_fact',
                answer=f'回答-{i:02d}-' + ('答' * 800),
                refused=False,
                citations=[],
                facts=[],
                created_by='admin',
            ))
        s.commit()

        # history_turns=0 返回空
        assert _load_qa_history(s, tid, None, 0) == []
        # 默认 None 按 6000 字总预算从最新向早期自动滑动截断（每轮 ~1010 字 -> 保留最新 5 轮）
        hist_auto = _load_qa_history(s, tid, None, None)
        assert len(hist_auto) >= 5
        assert sum(len(q) + len(a) for q, a in hist_auto) <= 6000
        assert hist_auto[-1][0].startswith('问题-12-')

        # 短轮次传入 history_turns=8（突破旧 5 轮硬上限）
        s.query(m.QaRecord).filter_by(tenant_id=tid).delete()
        for i in range(1, 10):
            s.add(m.QaRecord(
                tenant_id=tid,
                policy_id='POL-C911-HITECH',
                question=f'短问-{i}',
                question_type='policy_fact',
                answer=f'短答-{i}',
                refused=False,
                citations=[],
                facts=[],
                created_by='admin',
            ))
        s.commit()
        hist_8 = _load_qa_history(s, tid, 'POL-C911-HITECH', 8)
        assert len(hist_8) == 8
        assert hist_8[0][0] == '短问-2' and hist_8[-1][0] == '短问-9'


def test_c9_11_multi_attachment_sandbox_magic_cleanup_and_record_session_ops(
    client,
    session_factory,
    admin_token,
    auth_headers,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    meta = _seed_c9_11_env(session_factory, tmp_path, monkeypatch)
    tid = meta['tenant_id']
    ah = auth_headers(admin_token)

    # 准备第二租户用户用于跨租户 404 验证
    t_b = client.post('/api/auth/tenants', json={'name': '租户B-C911', 'code': 'tenant_c911_b'}, headers=ah).json()['id']
    client.post(
        '/api/auth/users',
        json={'username': 'c911_user_b', 'display_name': 'B用户', 'password': 'UserPass123!', 'role': 'reader', 'tenant_id': t_b},
        headers=ah,
    )
    bh = auth_headers(client.post('/api/auth/login', json={'username': 'c911_user_b', 'password': 'UserPass123!'}).json()['token'])

    # 1) 禁止 tenant_id 参数
    assert client.post('/api/qa/attachments?tenant_id=1', files={'file': ('a.txt', b'hello', 'text/plain')}, headers=ah).status_code == 422
    assert client.delete('/api/qa/sessions?tenant_id=1', headers=ah).status_code == 422

    # 2) 文件头魔数拦截 422 且自动清理落盘临时文件
    bad_uploads = [
        ('fake.pdf', b'<html>not a pdf</html>', 'application/pdf'),
        ('fake.docx', b'not a zip archive', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
        ('fake.png', b'not a png', 'image/png'),
        ('fake.jpg', b'not a jpg', 'image/jpeg'),
        ('binary.txt', b'hello\x00world', 'text/plain'),
    ]
    for fname, raw, mime in bad_uploads:
        r_bad = client.post('/api/qa/attachments', files={'file': (fname, raw, mime)}, headers=ah)
        assert r_bad.status_code == 422, fname
        assert r_bad.json()['detail']['code'] == 'invalid_attachment_magic', fname
    att_dir = meta['storage'] / 'qa_attachments' / str(tid)
    if att_dir.exists():
        assert list(att_dir.iterdir()) == []

    # 3) 一次上传 4 份合法多格式材料（>2 个，含大文本 >20000 字 + 身份证/银行卡 PII + 合法 PDF/DOCX）
    big_txt = ('企业研发项目可行性说明：' + ('研发内容详述。' * 3000) + '\n联系人身份证：11010519491231002X，对公银行账号：6222021001123456789。').encode('utf-8')
    docx_bytes = _make_minimal_docx_bytes('这是补充 Word 材料，说明我司近三年研发投入持续增长。')
    pdf_bytes = _make_minimal_pdf_bytes('PolicyGuard PDF Attachment Sample Text for Testing C9.11 Sandbox.')
    md_bytes = '# 补充清单\n已具备核心自主知识产权与软件著作权。'.encode('utf-8')

    up_resp = client.post(
        '/api/qa/attachments',
        files=[
            ('files', ('大文档说明.txt', big_txt, 'text/plain')),
            ('files', ('研发情况.docx', docx_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')),
            ('files', ('技术摘要.pdf', pdf_bytes, 'application/pdf')),
            ('files', ('补充清单.md', md_bytes, 'text/markdown')),
        ],
        headers=ah,
    )
    assert up_resp.status_code == 200
    uploaded = up_resp.json()
    assert len(uploaded) == 4
    att_ids = [a['id'] for a in uploaded]
    assert all('storage_path' not in a for a in uploaded)

    # GET /api/qa/attachments 按会话列出托盘附件
    tray_global = client.get('/api/qa/attachments', headers=ah)
    assert tray_global.status_code == 200
    assert [a['id'] for a in tray_global.json()] == att_ids
    assert client.get('/api/qa/attachments', params={'policy_id': 'POL-C911-HITECH'}, headers=ah).json() == []

    # 跨租户删除托盘附件 -> 404
    assert client.delete(f'/api/qa/attachments/{att_ids[0]}', headers=bh).status_code == 404

    # 模拟伴生 OCR 缓存文件，验证 DELETE /api/qa/attachments/{id} 提交后连带清理主文件 + .ocr.txt + .ocr.json
    with session_factory() as s:
        att_last = s.get(m.QaAttachment, att_ids[-1])
        assert att_last is not None
        p_main = Path(att_last.storage_path)
        p_ocr_txt = Path(f'{att_last.storage_path}.ocr.txt')
        p_ocr_json = Path(f'{att_last.storage_path}.ocr.json')
        p_ocr_txt.write_text('ocr text', encoding='utf-8')
        p_ocr_json.write_text('[]', encoding='utf-8')
        assert p_main.is_file() and p_ocr_txt.is_file() and p_ocr_json.is_file()

    del_att = client.delete(f'/api/qa/attachments/{att_ids[-1]}', headers=ah)
    assert del_att.status_code == 200
    assert not p_main.exists() and not p_ocr_txt.exists() and not p_ocr_json.exists()

    remaining_ids = att_ids[:3]

    # 4) 附件沙盒注入 + PII 脱敏 + 大文本预算节选 + 纯附件必作答
    with session_factory() as s:
        # 跨租户引用附件 -> 404
        with pytest.raises(EnterpriseServiceError) as exc_ct:
            ask_policy_qa(s, meta['other_tenant_id'], '分析附件', attachment_ids=remaining_ids)
        assert exc_ct.value.status_code == 404

        cap_llm = _CapturingStreamLlm(['已结合您上传的三份补充材料为您整理出核心亮点。'])
        evts = list(ask_policy_qa_stream(
            s,
            tid,
            '请结合我上传的补充材料总结项目亮点',
            policy_id=None,
            attachment_ids=remaining_ids,
            actor={'sub': 'admin', 'role': 'admin', 'uid': meta['user_id'], 'tenant_id': tid},
            llm_client=cap_llm,
        ))
        done_att = evts[-1]['data']
        assert done_att['refused'] is False
        assert done_att['citations'] == []
        assert len(done_att['attachments']) == 3
        rec_id = done_att['id']

        sent_user_content = cap_llm.seen_messages[0][-1]['content']
        assert '<qa_attachment_sandbox filename="大文档说明.txt">' in sent_user_content
        assert '<qa_attachment_sandbox filename="研发情况.docx">' in sent_user_content
        assert '[已按上下文预算节选]' in sent_user_content
        assert '11010519491231002X' not in sent_user_content
        assert '6222021001123456789' not in sent_user_content

        # 5) replace_record_id 原地重生成：复用已绑定附件 + 保持原 ID + 断连保留原记录
        with pytest.raises(EnterpriseServiceError) as exc_rep_ct:
            ask_policy_qa(s, meta['other_tenant_id'], '重生成', replace_record_id=rec_id, llm_client=cap_llm)
        assert exc_rep_ct.value.status_code == 404

        cancel_ev = threading.Event()
        abort_llm = _CapturingStreamLlm(['半截重生成文本', '后续被取消'])
        gen_abort = ask_policy_qa_stream(
            s, tid, '请结合我上传的补充材料总结项目亮点',
            policy_id=None,
            replace_record_id=rec_id,
            llm_client=abort_llm,
            cancel_event=cancel_ev,
        )
        assert next(gen_abort)['event'] == 'meta'
        assert next(gen_abort)['event'] == 'delta'
        cancel_ev.set()
        assert list(gen_abort) == []
        # 原记录完好无损
        orig_row = s.get(m.QaRecord, rec_id)
        assert orig_row is not None and '已结合您上传的三份补充材料' in (orig_row.answer or '')

        regen_llm = _CapturingStreamLlm(['原地重新生成后的完整分析结果。'])
        evts_regen = list(ask_policy_qa_stream(
            s, tid, '请结合我上传的补充材料总结项目亮点',
            policy_id=None,
            replace_record_id=rec_id,
            llm_client=regen_llm,
        ))
        done_regen = evts_regen[-1]['data']
        assert done_regen['id'] == rec_id
        assert done_regen['answer'] == '原地重新生成后的完整分析结果。'
        assert len(done_regen['attachments']) == 3
        assert '<qa_attachment_sandbox filename="大文档说明.txt">' in regen_llm.seen_messages[0][-1]['content']

        # 为绑定的附件创建伴生 OCR 缓存，准备测试 DELETE /api/qa/records/{id}
        rec_att_paths = [
            Path(a.storage_path)
            for a in s.query(m.QaAttachment).filter_by(record_id=rec_id).all()
        ]
        assert len(rec_att_paths) == 3
        for p in rec_att_paths:
            Path(f'{p}.ocr.txt').write_text('ocr', encoding='utf-8')
            Path(f'{p}.ocr.json').write_text('[]', encoding='utf-8')

    # 6) 跨租户删除记录 -> 404；同租户 DELETE /api/qa/records/{id} 联动删盘 + 写审计
    assert client.delete(f'/api/qa/records/{rec_id}', headers=bh).status_code == 404
    del_rec = client.delete(f'/api/qa/records/{rec_id}', headers=ah)
    assert del_rec.status_code == 200
    assert del_rec.json()['deleted_id'] == rec_id
    assert del_rec.json()['removed_attachments'] == 3
    for p in rec_att_paths:
        assert not p.exists()
        assert not Path(f'{p}.ocr.txt').exists()
        assert not Path(f'{p}.ocr.json').exists()

    # 7) DELETE /api/qa/sessions 仅清空目标会话，不影响其他会话
    up_sess_a = client.post(
        '/api/qa/attachments',
        data={'policy_id': 'POL-C911-HITECH'},
        files={'file': ('hitech.txt', '高企补充材料内容。'.encode('utf-8'), 'text/plain')},
        headers=ah,
    ).json()
    with session_factory() as s:
        s.add(m.QaRecord(
            tenant_id=tid, policy_id='POL-C911-HITECH', question='高企会话问题',
            question_type='policy_fact', answer='高企会话回答', refused=False, citations=[], facts=[],
        ))
        s.add(m.QaRecord(
            tenant_id=tid, policy_id=None, question='全库保留问题',
            question_type='policy_fact', answer='全库保留回答', refused=False, citations=[], facts=[],
        ))
        s.commit()
        p_sess_att = Path(s.get(m.QaAttachment, up_sess_a[0]['id']).storage_path)
        Path(f'{p_sess_att}.ocr.txt').write_text('ocr', encoding='utf-8')

    clr = client.delete('/api/qa/sessions', params={'policy_id': 'POL-C911-HITECH'}, headers=ah)
    assert clr.status_code == 200
    assert clr.json()['deleted_records'] == 1
    assert clr.json()['removed_attachments'] == 1
    assert not p_sess_att.exists() and not Path(f'{p_sess_att}.ocr.txt').exists()

    with session_factory() as s:
        assert s.query(m.QaRecord).filter_by(tenant_id=tid, policy_id='POL-C911-HITECH').count() == 0
        assert s.query(m.QaRecord).filter_by(tenant_id=tid, policy_id=None).count() == 1
        assert s.query(m.AuditLog).filter_by(action='qa_record_delete').count() == 1
        assert s.query(m.AuditLog).filter_by(action='qa_session_clear').count() == 1


def test_c9_11_migration_init_prod_bundle_and_frontend_markers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('SEED_DEMO_DATA', '0')
    monkeypatch.setenv('POLICYGUARD_ADMIN_PASSWORD', 'AdminInitPass9!')
    monkeypatch.setenv('POLICYGUARD_REVIEWER_PASSWORD', 'ReviewInitPass9!')
    monkeypatch.setenv('POLICYGUARD_READER_PASSWORD', 'ReaderInitPass9!')

    db_path = tmp_path / 'c911_mig.db'
    db_url = f'sqlite:///{db_path.as_posix()}'
    eng = create_engine(db_url)

    # 先跑 init_prod（内含 migrate_c9_11），再重复跑两次确认双幂等
    r1 = run_init_prod(engine=eng, database_url=db_url, skip_import=True)
    assert r1['ok'] is True
    assert r1['migrations']['c9_11_qa_attachments']['ok'] is True
    tables = set(inspect(eng).get_table_names())
    assert 'qa_attachments' in tables
    qa_cols = {c['name'] for c in inspect(eng).get_columns('qa_records')}
    assert 'attachments_json' in qa_cols

    m1 = migrate_c9_11(engine=eng)
    m2 = migrate_c9_11(engine=eng)
    assert m1['ok'] is True and m2['ok'] is True
    assert m2['qa_records_attachments_json_added'] is False
    assert m2['qa_attachments_table_created'] is False

    r2 = run_init_prod(engine=eng, database_url=db_url, skip_import=True)
    assert r2['ok'] is True
    eng.dispose()

    # 离线打包清单必须排除 qa_attachments
    if (ROOT / 'frontend' / 'dist' / 'index.html').is_file():
        report = build_offline_bundle(root=ROOT, skip_images=True, dry_run=True)
        assert report['ok'] is True
        assert 'qa_attachments' in report['excluded_patterns']

    # 前端源码关键标识核查（容器测试未挂载 frontend 时跳过）
    qa_vue = ROOT / 'frontend' / 'src' / 'views' / 'QaView.vue'
    if qa_vue.is_file():
        txt = qa_vue.read_text(encoding='utf-8')
        assert '.att-tray' in txt
        assert '清空对话' in txt
        assert '撤回/删除' in txt
        assert 'replace_record_id' in txt
        assert '添加补充材料' in txt
        assert 'is-refused' not in txt
        assert '携带最近' not in txt
