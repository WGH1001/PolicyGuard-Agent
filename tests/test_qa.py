# -*- coding: utf-8 -*-
"""C6 · 政策问答（五类分流 + 三道前置拦截 + 引用校验转拒答 + 50 题评测集 + 隔离与卫生）。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend import models as m
from backend.services.qa import ask_policy_qa, classify_question
from core.citation_gate import validate_qa_citations
from core.text_normalize import extract_text_legacy, sha256_bytes, sha256_text


def _seed_qa_corpus(client, session_factory, admin_token, auth_headers, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    storage = tmp_path / 'qa_storage'
    storage.mkdir(parents=True)
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage))
    monkeypatch.setenv('PI_DATA_ROOT', str(tmp_path / 'no_data'))

    def _add_pol(session, pid, title, text, *, status='active', rev_of=None, supersedes=None, doc_no=None):
        rel_key = f'policies/{pid}/body.txt'
        fp = storage / rel_key
        fp.parent.mkdir(parents=True, exist_ok=True)
        raw = text.encode('utf-8')
        fp.write_bytes(raw)
        fsha = sha256_bytes(raw)
        ext = extract_text_legacy(raw, '.txt')
        session.merge(m.Policy(
            policy_id=pid, title=title, issuer='主管机关', document_no=doc_no,
            policy_type='资质认定', region_code='110000', region_name='北京市',
            status=status, revision_of=rev_of, supersedes=supersedes,
            source_url=f'https://www.beijing.gov.cn/{pid.lower()}',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text=ext, raw_text_available=True, raw_text_sha256=sha256_text(ext),
        ))
        session.flush()
        fid = f'F-{pid}'
        session.merge(m.PolicyFile(
            file_id=fid, policy_id=pid, role='body', storage_key=rel_key,
            sha256=fsha, extracted_sha256=fsha, extracted_text=ext,
            mime_type='text/plain', parse_status='parsed', origin='legacy',
            source_url=f'https://www.beijing.gov.cn/{pid.lower()}-file',
        ))
        session.flush()
        cid = f'CL-{pid}-1'
        session.merge(m.PolicyClause(
            clause_id=cid, policy_id=pid, file_id=fid, seq=1, clause_no='第一条',
            char_start=0, char_end=len(ext), text=ext, source_sha256=fsha,
        ))
        return {'policy_id': pid, 'clause_id': cid, 'start': 0, 'end': len(ext), 'quote': ext}

    with session_factory() as s:
        s.merge(m.Region(region_code='000000', region_name='全国', level='national'))
        s.merge(m.Region(region_code='110000', region_name='北京市', parent_code='000000', level='provincial'))
        s.merge(m.Industry(industry_code='I', industry_name='信息传输', is_selectable=False))
        s.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', parent_code='I', is_selectable=True))
        s.flush()
        hitech_old = _add_pol(
            s, 'POL-HITECH-OLD', '高新技术企业认定管理办法（旧版）',
            '高新技术企业旧版规定：申报企业须具备自主知识产权并满足研发费用比例要求，执行旧版口径。',
            status='superseded', doc_no='旧发〔2020〕1号',
        )
        hitech = _add_pol(
            s, 'POL-HITECH-CUR', '北京市高新技术企业认定与扶持政策',
            '第一条 北京市行政区域内注册的居民企业申报高新技术企业认定，需满足核心自主知识产权、科技人员占比不低于10%、研发费用占比要求、科技成果转化及申报材料清单流程，资格有效期三年，自2026年1月1日起执行，依据京科发〔2026〕8号实施。面向软件和信息技术服务业及网络安全中小企业开放申报。',
            status='active', rev_of='POL-HITECH-OLD', supersedes='POL-HITECH-OLD', doc_no='京科发〔2026〕8号',
        )
        tax = _add_pol(
            s, 'POL-TAX-CUR', '研发费用税前加计扣除政策公告',
            '第一条 企业开展研发活动实际发生的研发费用，未形成无形资产的在据实扣除基础上再按100%在税前加计扣除；形成无形资产的按成本200%税前摊销。适用科技型中小企业与软件企业，委托境外研发费用口径按财税规定办理，自2023年1月1日起长期执行，下一步提交留存备查资料。',
            status='active', doc_no='公告2023年第7号',
        )
        closed_sme = _add_pol(
            s, 'POL-SME-CLOSED', '专精特新中小企业申报通知（已失效）',
            '第一条 已失效的专精特新中小企业申报通知提及创新能力和专业化适用对象要求，截止2025年5月30日。',
            status='closed',
        )
        s.merge(m.Policy(
            policy_id='POL-LINK-QA', title='仅外链政策', issuer='某部门',
            policy_type='资质认定', region_code='110000', region_name='北京市', status='active',
            source_url='https://www.beijing.gov.cn/link-qa',
            content_status='link_only', body_status_label='正文待补充（仅外链）',
            auto_interpretation_enabled=False, raw_text=None, raw_text_available=False,
        ))
        s.commit()

    ah = auth_headers(admin_token)
    ent = client.post('/api/enterprises', json={'name': '北京双湃智安'}, headers=ah).json()
    client.post(f"/api/enterprises/{ent['id']}/activate", headers=ah)
    client.post(
        f"/api/enterprises/{ent['id']}/profile/confirm",
        json={
            'region_code': '110000', 'industry_code': 'I65', 'scale': '中小企业',
            'keywords': ['网络安全', '数据安全', '人工智能'],
            'qualifications': ['高新技术企业', '科技型中小企业'],
        },
        headers=ah,
    )
    return {
        'active_hitech': hitech,
        'active_tax': tax,
        'closed_sme': closed_sme,
        'old_hitech': hitech_old,
        'ent_id': ent['id'],
        'ah': ah,
    }


def test_qa_gates_link_only_no_key_and_citation_refusal(
    client, session_factory, admin_token, auth_headers, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _seed_qa_corpus(client, session_factory, admin_token, auth_headers, tmp_path, monkeypatch)
    ah = ctx['ah']
    monkeypatch.delenv('PRIVATE_API_KEY', raising=False)

    # GET /api/qa/policies 仅返回 full_text
    opts = client.get('/api/qa/policies', headers=ah)
    assert opts.status_code == 200
    opt_ids = {o['policy_id'] for o in opts.json()}
    assert 'POL-HITECH-CUR' in opt_ids
    assert 'POL-LINK-QA' not in opt_ids

    # tenant_id 注入 -> 422
    assert client.post('/api/qa/ask', json={'question': '测试', 'tenant_id': 99}, headers=ah).status_code == 422

    # link_only -> 409 policy_not_interpretable
    lo = client.post('/api/qa/ask', json={'question': '这条政策讲什么？', 'policy_id': 'POL-LINK-QA'}, headers=ah)
    assert lo.status_code == 409
    assert lo.json()['detail']['code'] == 'policy_not_interpretable'

    # 资格类提问与无直接命中提问均取消 0-Token 秒拒，无 PRIVATE_API_KEY 时合法报 503
    qb = client.post('/api/qa/ask', json={'question': '双湃智安符合专精特新小巨人吗？', 'policy_id': 'POL-HITECH-CUR'}, headers=ah)
    assert qb.status_code == 503
    assert qb.json()['detail']['code'] == 'llm_not_configured'

    ne = client.post('/api/qa/ask', json={'question': '今天火星上气压多少帕？', 'policy_id': 'POL-HITECH-CUR'}, headers=ah)
    assert ne.status_code == 503
    assert ne.json()['detail']['code'] == 'llm_not_configured'

    # 有证据且无 PRIVATE_API_KEY -> 503 llm_not_configured
    nk = client.post('/api/qa/ask', json={'question': '高新技术企业研发费用占比要求是什么？', 'policy_id': 'POL-HITECH-CUR'}, headers=ah)
    assert nk.status_code == 503
    assert nk.json()['detail']['code'] == 'llm_not_configured'

    # Mock LLM 返回 fake clause_id / quote_mismatch / fact_not_found -> 非破坏性过滤：剔除坏引文 + 写审计 + 保留正文不吞字变红框
    h = ctx['active_hitech']
    with session_factory() as s:
        tid = s.query(m.Tenant).filter_by(code='policyguard').first().id
        for bad_label, payload in [
            ('fake_clause', {'answer': '根据原文回答。', 'citations': [{'clause_id': 'CL-FAKE', 'char_start': 0, 'char_end': 5, 'quote': '假的'}]}),
            ('quote_mismatch', {'answer': '根据原文回答。', 'citations': [{'clause_id': h['clause_id'], 'char_start': 0, 'char_end': 10, 'quote': '篡改过的内容片段测试'}]}),
            ('fact_not_found', {'answer': '最高奖励9999万元，截止2099年12月31日。', 'citations': [{'clause_id': h['clause_id'], 'char_start': h['start'], 'char_end': h['end'], 'quote': h['quote']}]}),
        ]:
            mock_llm = SimpleNamespace(chat=lambda *a, p=payload, **kw: SimpleNamespace(content=json.dumps(p, ensure_ascii=False)))
            res = ask_policy_qa(s, tid, '高新技术企业研发费用占比要求是什么？', policy_id='POL-HITECH-CUR', llm_client=mock_llm)
            s.commit()
            assert res['refused'] is False, bad_label
            assert res['answer'] == payload['answer'], bad_label
            assert res['citations'] == [], bad_label
            assert 'model_env' not in res and 'model_name' not in res
        filtered_audits = s.query(m.AuditLog).filter_by(action='qa_citation_filtered').all()
        assert len(filtered_audits) == 3

        # 非现行政策 closed 缺 [状态:closed] 被拦截；含标记通过
        cl_p = ctx['closed_sme']
        no_marker = validate_qa_citations(s, tid, {
            'policy_id': 'POL-SME-CLOSED',
            'answer': cl_p['quote'],
            'citations': [{'clause_id': cl_p['clause_id'], 'char_start': 0, 'char_end': cl_p['end'], 'quote': cl_p['quote']}],
        })
        assert no_marker['accepted'] is False
        assert any(e['code'] == 'status_marker_missing' for e in no_marker['errors'])

        with_marker = validate_qa_citations(s, tid, {
            'policy_id': 'POL-SME-CLOSED',
            'answer': f"[状态:closed] 原文规定截止2025年5月30日。",
            'citations': [{'clause_id': cl_p['clause_id'], 'char_start': 0, 'char_end': cl_p['end'], 'quote': cl_p['quote']}],
        })
        # 仅剩 fact_semantics_uncertain -> 保留引文且 semantic_verified=False
        assert with_marker['accepted'] is True
        assert with_marker['has_uncertain_semantics'] is True
        assert len(with_marker['citations']) == 1
        assert all(f['semantic_verified'] is False for f in with_marker['facts'])

    # 跨租户读取问答记录 -> 404
    t_b = client.post('/api/auth/tenants', json={'name': '租户B', 'code': 'tenant_qa_b'}, headers=ah).json()['id']
    client.post(
        '/api/auth/users',
        json={'username': 'qa_b_u', 'display_name': 'B', 'password': 'UserPass123!', 'role': 'reader', 'tenant_id': t_b},
        headers=ah,
    )
    bh = auth_headers(client.post('/api/auth/login', json={'username': 'qa_b_u', 'password': 'UserPass123!'}).json()['token'])
    rec_id = client.get('/api/qa/records', headers=ah).json()['items'][0]['id']
    assert client.get(f'/api/qa/records/{rec_id}', headers=bh).status_code == 404


def test_qa_eval_50_questions_offline(
    client, session_factory, admin_token, auth_headers, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _seed_qa_corpus(client, session_factory, admin_token, auth_headers, tmp_path, monkeypatch)
    fixture_path = Path('tests/fixtures/qa_eval_50.json')
    cases = json.loads(fixture_path.read_text(encoding='utf-8'))
    assert len(cases) == 50

    with session_factory() as s:
        tid = s.query(m.Tenant).filter_by(code='policyguard').first().id
        passed = 0
        for case in cases:
            pol_info = ctx[case['policy_key']]
            marker = '[状态:closed] ' if case['policy_key'] == 'closed_sme' else ''
            mock_payload = {
                'answer': f"{marker}{pol_info['quote']}",
                'citations': [{
                    'clause_id': pol_info['clause_id'],
                    'char_start': pol_info['start'],
                    'char_end': pol_info['end'],
                    'quote': pol_info['quote'],
                }],
            }
            mock_llm = SimpleNamespace(chat=lambda *a, p=mock_payload, **kw: SimpleNamespace(content=json.dumps(p, ensure_ascii=False)))
            res = ask_policy_qa(
                s, tid, case['question'], policy_id=pol_info['policy_id'], llm_client=mock_llm,
            )
            assert res['question_type'] == case['expected_type'], (case['id'], res['question_type'], case['expected_type'])
            assert res['refused'] is case['expected_refused'], (case['id'], res['refused'], res['refusal_reason'])
            if case.get('expect_qualification_notice'):
                assert '不构成' in (res['answer'] or ''), case['id']
            if case.get('expect_version_degraded'):
                assert '暂未收录' in (res['answer'] or ''), case['id']
            if not res['refused']:
                assert len(res['citations']) >= 1, case['id']
            assert 'model_env' not in res and 'model_name' not in res
            passed += 1
        s.commit()
        assert passed == 50
        assert s.query(m.QaRecord).filter_by(tenant_id=tid).count() == 50


def test_qa_version_comparison_dual_citation_whitelist(
    client, session_factory, admin_token, auth_headers, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _seed_qa_corpus(client, session_factory, admin_token, auth_headers, tmp_path, monkeypatch)
    cur = ctx['active_hitech']
    old = ctx['old_hitech']
    tax = ctx['active_tax']

    dual_cites = [
        {'clause_id': cur['clause_id'], 'char_start': cur['start'], 'char_end': cur['end'], 'quote': cur['quote']},
        {'clause_id': old['clause_id'], 'char_start': old['start'], 'char_end': old['end'], 'quote': old['quote']},
    ]
    with session_factory() as s:
        tid = s.query(m.Tenant).filter_by(code='policyguard').first().id
        # 1) 缺少 [状态:superseded] 标记 -> 非破坏性逐条过滤：剔除缺标记的旧版引文，保留合法现行引文且保留正文
        missing_marker_payload = {
            'answer': f"新版规定：{cur['quote']} 旧版规定：{old['quote']}",
            'citations': dual_cites,
        }
        mock_missing = SimpleNamespace(
            chat=lambda *a, p=missing_marker_payload, **kw: SimpleNamespace(content=json.dumps(p, ensure_ascii=False))
        )
        res_missing = ask_policy_qa(
            s, tid, '北京高企新版和旧版有什么区别？', policy_id='POL-HITECH-CUR', llm_client=mock_missing,
        )
        assert res_missing['question_type'] == 'version_comparison'
        assert res_missing['refused'] is False
        assert all(c['policy_id'] != 'POL-HITECH-OLD' for c in res_missing['citations'])
        assert len(res_missing['citations']) == 1
        assert res_missing['citations'][0]['policy_id'] == 'POL-HITECH-CUR'

        # 直接核验 citation_gate 返回 status_marker_missing
        gate_missing = validate_qa_citations(s, tid, {
            'policy_id': 'POL-HITECH-CUR',
            'allowed_policy_ids': ['POL-HITECH-CUR', 'POL-HITECH-OLD'],
            **missing_marker_payload,
        })
        assert gate_missing['accepted'] is False
        assert any(e['code'] == 'status_marker_missing' for e in gate_missing['errors'])

        # 2) 含 [状态:superseded] 且双引均逐字合法 -> 通过并返回 2 条引用
        valid_dual_payload = {
            'answer': f"[状态:superseded] 新版：{cur['quote']} 旧版：{old['quote']}",
            'citations': dual_cites,
        }
        mock_valid = SimpleNamespace(
            chat=lambda *a, p=valid_dual_payload, **kw: SimpleNamespace(content=json.dumps(p, ensure_ascii=False))
        )
        res_valid = ask_policy_qa(
            s, tid, '北京高企新版和旧版有什么区别？', policy_id='POL-HITECH-CUR', llm_client=mock_valid,
        )
        assert res_valid['question_type'] == 'version_comparison'
        assert res_valid['refused'] is False
        assert len(res_valid['citations']) == 2
        assert {c['policy_id'] for c in res_valid['citations']} == {'POL-HITECH-CUR', 'POL-HITECH-OLD'}

        # 3) 夹带白名单之外第三篇政策（POL-TAX-CUR）-> cross_policy_clause 仅剔除越界引文，保留 2 条合法双版引文
        extra_cite_payload = {
            'answer': f"[状态:superseded] 新版：{cur['quote']} 旧版：{old['quote']}",
            'citations': dual_cites + [
                {'clause_id': tax['clause_id'], 'char_start': tax['start'], 'char_end': tax['end'], 'quote': tax['quote']},
            ],
        }
        gate_extra = validate_qa_citations(s, tid, {
            'policy_id': 'POL-HITECH-CUR',
            'allowed_policy_ids': ['POL-HITECH-CUR', 'POL-HITECH-OLD'],
            **extra_cite_payload,
        })
        assert gate_extra['accepted'] is False
        assert any(e['code'] == 'cross_policy_clause' for e in gate_extra['errors'])

        mock_extra = SimpleNamespace(
            chat=lambda *a, p=extra_cite_payload, **kw: SimpleNamespace(content=json.dumps(p, ensure_ascii=False))
        )
        res_extra = ask_policy_qa(
            s, tid, '北京高企新版和旧版有什么区别？', policy_id='POL-HITECH-CUR', llm_client=mock_extra,
        )
        assert res_extra['refused'] is False
        assert {c['policy_id'] for c in res_extra['citations']} == {'POL-HITECH-CUR', 'POL-HITECH-OLD'}
        assert s.query(m.AuditLog).filter_by(action='qa_citation_filtered').count() >= 2

        # 4) 补贴/资助/可申请金额问法均归类为适用条件对照分析（qualification_analysis）
        for q_text in ('我司能拿多少补贴？', '今年能拿多少资助？', '最多能申请多少？'):
            assert classify_question(q_text) == 'qualification_analysis', q_text
        s.commit()


def test_c6_modules_have_no_print_or_demo_tenant() -> None:
    targets = [
        Path('core/policy_retriever.py'),
        Path('backend/services/self_check.py'),
        Path('backend/services/qa.py'),
        Path('backend/routers/self_checks.py'),
        Path('backend/routers/qa.py'),
    ]
    for p in targets:
        text = p.read_text(encoding='utf-8')
        assert 'print(' not in text, f'{p} contains print('
        assert 'DEMO_TENANT' not in text, f'{p} contains DEMO_TENANT'
