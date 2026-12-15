# -*- coding: utf-8 -*-
"""C5 · 引用闸门 18 项校验测试（10 类拒绝 + J1/J3/J7 + 两批实库检查 11 先验，100% 离线 0-Token）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend import models as m
from backend.database import create_schema, get_engine, get_session_factory
from core.citation_gate import (
    INTERPRETATION_SECTIONS,
    SourceVerificationError,
    read_verified,
    resolve_verified_source_path,
    validate_citations,
)
from core.text_normalize import (
    extract_text_bj27,
    extract_text_legacy,
    sha256_bytes,
    sha256_text,
)


def _setup_synthetic_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, policy_status: str = 'active'):
    storage = tmp_path / 'storage'
    storage.mkdir(parents=True)
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage))
    monkeypatch.setenv('PI_DATA_ROOT', str(tmp_path / 'empty_data'))

    body_text = (
        '第一条 支持北京市软件企业开展研发活动，最高奖励500万元。\n'
        '第二条 申报截止时间为2026年12月31日，依据京经信发〔2026〕18号执行。\n'
    )
    rel_key = 'policies/POL-G1/body.txt'
    file_path = storage / rel_key
    file_path.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = body_text.encode('utf-8')
    file_path.write_bytes(raw_bytes)
    fsha = sha256_bytes(raw_bytes)

    extracted = extract_text_legacy(raw_bytes, '.txt')
    assert extracted == body_text.strip()
    c1_start = 0
    c1_end = extracted.index('\n')
    c2_start = c1_end + 1
    c2_end = len(extracted)

    # 另一篇政策（测试跨政策条款拒绝）
    other_text = '其他政策第一条内容，不可跨政策引用。'
    other_key = 'policies/POL-OTHER/other.txt'
    other_path = storage / other_key
    other_path.parent.mkdir(parents=True, exist_ok=True)
    other_bytes = other_text.encode('utf-8')
    other_path.write_bytes(other_bytes)
    osha = sha256_bytes(other_bytes)
    other_ext = extract_text_legacy(other_bytes, '.txt')

    db_path = tmp_path / 'gate.db'
    engine = get_engine(f'sqlite:///{db_path.as_posix()}')
    create_schema(engine)
    SessionLocal = get_session_factory(engine)

    with SessionLocal() as s:
        s.add(m.Tenant(id=1, code='t1', name='租户一'))
        s.add(m.Region(region_code='110000', region_name='北京市', level='provincial'))
        s.flush()
        ent = m.Enterprise(
            tenant_id=1, name='测试企业', region_code='110000', industry_code='I65',
            profile_status='confirmed', is_active=True,
        )
        s.add(ent)
        s.flush()
        prof = m.EnterpriseProfile(
            tenant_id=1, enterprise_id=ent.id, region_code='110000', industry_code='I65',
        )
        s.add(prof)
        s.add(m.Policy(
            policy_id='POL-G1', title='测试奖励政策', issuer='北京市经信局',
            document_no='京经信发〔2026〕18号', policy_type='财政补贴',
            region_code='110000', region_name='北京市', status=policy_status,
            source_url='https://www.beijing.gov.cn/test',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text=extracted, raw_text_available=True, raw_text_sha256=sha256_text(extracted),
        ))
        s.add(m.Policy(
            policy_id='POL-OTHER', title='另一政策', policy_type='财政补贴',
            region_code='110000', region_name='北京市', status='active',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text=other_ext, raw_text_available=True, raw_text_sha256=sha256_text(other_ext),
        ))
        s.flush()
        s.add(m.PolicyFile(
            file_id='F-G1', policy_id='POL-G1', role='body', storage_key=rel_key,
            sha256=fsha, extracted_sha256=fsha, extracted_text=extracted,
            mime_type='text/plain', parse_status='parsed', origin='legacy',
            source_url='https://www.beijing.gov.cn/test-file',
        ))
        s.add(m.PolicyFile(
            file_id='F-OTHER', policy_id='POL-OTHER', role='body', storage_key=other_key,
            sha256=osha, extracted_sha256=osha, extracted_text=other_ext,
            mime_type='text/plain', parse_status='parsed', origin='legacy',
        ))
        s.flush()
        s.add(m.PolicyClause(
            clause_id='CL-1', policy_id='POL-G1', file_id='F-G1', seq=1, clause_no='第一条',
            char_start=c1_start, char_end=c1_end, text=extracted[c1_start:c1_end], source_sha256=fsha,
        ))
        s.add(m.PolicyClause(
            clause_id='CL-2', policy_id='POL-G1', file_id='F-G1', seq=2, clause_no='第二条',
            char_start=c2_start, char_end=c2_end, text=extracted[c2_start:c2_end], source_sha256=fsha,
        ))
        s.add(m.PolicyClause(
            clause_id='CL-OTHER', policy_id='POL-OTHER', file_id='F-OTHER', seq=1, clause_no='第一条',
            char_start=0, char_end=len(other_ext), text=other_ext, source_sha256=osha,
        ))
        s.commit()
        prof_id = int(prof.id)

    return SessionLocal, prof_id, extracted, (c1_start, c1_end), (c2_start, c2_end)


def _valid_payload(
    prof_id: int,
    extracted: str,
    c1: tuple[int, int],
    *,
    clause_id: str = 'CL-1',
    prefix: str = '',
    extra_cite: dict | None = None,
):
    quote = extracted[c1[0]:c1[1]]
    sections = []
    for name in INTERPRETATION_SECTIONS:
        cite = {
            'clause_id': clause_id,
            'char_start': c1[0],
            'char_end': c1[1],
            'quote': quote,
        }
        if extra_cite:
            cite.update(extra_cite)
        sections.append({
            'section': name,
            'content': f'{prefix}{quote}' if prefix else quote,
            'citations': [cite],
        })
    return {'policy_id': 'POL-G1', 'profile_id': prof_id, 'sections': sections}


def test_ten_blueprint_rejection_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    SessionLocal, prof_id, extracted, c1, c2 = _setup_synthetic_env(tmp_path, monkeypatch)

    with SessionLocal() as s:
        # 正例 + J1：服务端派生 title/source_url，忽略伪造值
        ok_payload = _valid_payload(
            prof_id, extracted, c1,
            extra_cite={'title': '伪造标题', 'source_url': 'https://evil.example/fake'},
        )
        ok_res = validate_citations(s, 1, ok_payload)
        assert ok_res['publishable'] is True, ok_res['errors']
        assert ok_res['review_status'] == 'auto_checked'
        assert ok_res['citations'][0]['title'] == '测试奖励政策'
        assert ok_res['citations'][0]['source_url'] == 'https://www.beijing.gov.cn/test-file'

        # 1. fake clause_id -> clause_not_found
        p1 = _valid_payload(prof_id, extracted, c1)
        p1['sections'][0]['citations'][0]['clause_id'] = 'CL-FAKE'
        assert any(e['code'] == 'clause_not_found' for e in validate_citations(s, 1, p1)['errors'])

        # 2. cross policy clause -> cross_policy_clause
        p2 = _valid_payload(prof_id, extracted, c1)
        p2['sections'][0]['citations'][0]['clause_id'] = 'CL-OTHER'
        assert any(e['code'] == 'cross_policy_clause' for e in validate_citations(s, 1, p2)['errors'])

        # 3. quote 改一字 -> quote_mismatch
        p3 = _valid_payload(prof_id, extracted, c1)
        p3['sections'][0]['citations'][0]['quote'] = extracted[c1[0]:c1[1]].replace('500', '600')
        assert any(e['code'] == 'quote_mismatch' for e in validate_citations(s, 1, p3)['errors'])

        # 4. char_start + 1 -> quote_mismatch
        p4 = _valid_payload(prof_id, extracted, c1)
        p4['sections'][0]['citations'][0]['char_start'] = c1[0] + 1
        assert any(e['code'] == 'quote_mismatch' for e in validate_citations(s, 1, p4)['errors'])

        # 5. char_end 越界 -> invalid_range
        p5 = _valid_payload(prof_id, extracted, c1)
        p5['sections'][0]['citations'][0]['char_end'] = len(extracted) + 5
        assert any(e['code'] == 'invalid_range' for e in validate_citations(s, 1, p5)['errors'])

        # 6. 引用另一条款的 quote/偏移 -> quote_mismatch（CL-1 配 CL-2 的 quote）
        p6 = _valid_payload(prof_id, extracted, c1)
        p6['sections'][0]['citations'][0]['quote'] = extracted[c2[0]:c2[1]]
        assert any(e['code'] == 'quote_mismatch' for e in validate_citations(s, 1, p6)['errors'])

        # 8. 少一段 -> section_missing
        p8 = _valid_payload(prof_id, extracted, c1)
        p8['sections'] = p8['sections'][:-1]
        assert any(e['code'] == 'section_missing' for e in validate_citations(s, 1, p8)['errors'])

        # 9. 空 citations -> citations_empty
        p9 = _valid_payload(prof_id, extracted, c1)
        p9['sections'][0]['citations'] = []
        assert any(e['code'] == 'citations_empty' for e in validate_citations(s, 1, p9)['errors'])

        # 7. file.extracted_sha256 改 '0' -> source_changed
        frow = s.get(m.PolicyFile, 'F-G1')
        frow.extracted_sha256 = '0' * 64
        s.flush()
        p7 = _valid_payload(prof_id, extracted, c1)
        assert any(e['code'] == 'source_changed' for e in validate_citations(s, 1, p7)['errors'])


def test_non_active_status_markers_and_j3_fact_modes_and_j7(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 10. superseded 合成用例缺 [状态:superseded] -> status_marker_missing；补齐后通过
    SessionLocal, prof_id, extracted, c1, c2 = _setup_synthetic_env(tmp_path, monkeypatch, policy_status='superseded')
    with SessionLocal() as s:
        p_miss = _valid_payload(prof_id, extracted, c1)
        res_miss = validate_citations(s, 1, p_miss)
        assert any(e['code'] == 'status_marker_missing' for e in res_miss['errors'])

        p_ok = _valid_payload(prof_id, extracted, c1, prefix='[状态:superseded]')
        # 注意：加了前缀后非逐字，会命中 fact_semantics_uncertain（不含硬错误 status_marker_missing）
        res_ok = validate_citations(s, 1, p_ok)
        assert not any(e['code'] == 'status_marker_missing' for e in res_ok['errors'])
        assert all(f['semantic_verified'] is False for f in res_ok['facts'])

        # J3: fact_not_found vs fact_semantics_uncertain
        p_missing_fact = _valid_payload(prof_id, extracted, c1)
        p_missing_fact['sections'][0]['content'] = '[状态:superseded] 最高补助999万元，截止2099年1月1日。'
        res_mf = validate_citations(s, 1, p_missing_fact)
        assert any(e['code'] == 'fact_not_found' and e['token'] == '999万元' for e in res_mf['errors'])
        assert any(e['code'] == 'fact_not_found' and e['token'] == '2099年1月1日' for e in res_mf['errors'])
        assert all(f['semantic_verified'] is False for f in res_mf['facts'])

        # J3: 精确元数据文号命中（非逐字解释句 -> fact_semantics_uncertain）
        p_uncertain = _valid_payload(prof_id, extracted, c2, clause_id='CL-2', prefix='[状态:superseded]')
        p_uncertain['sections'][0]['content'] = '[状态:superseded] 本政策依据京经信发〔2026〕18号印发实施。'
        res_u = validate_citations(s, 1, p_uncertain)
        assert any(e['code'] == 'fact_semantics_uncertain' for e in res_u['errors'])
        assert not any(e['code'] == 'fact_not_found' for e in res_u['errors'])
        assert all(f['semantic_verified'] is False for f in res_u['facts'])

        # J7: 非法形状 payload 不抛异常，返回结构化 errors
        res_j7 = validate_citations(s, 1, ['not', 'a', 'dict'])
        assert res_j7['publishable'] is False
        assert any(e['code'] == 'invalid_payload' for e in res_j7['errors'])


def test_path_traversal_blocked() -> None:
    for bad_key in ('../secret.txt', 'policies/../../etc/passwd', '/abs/path.txt', 'a\\b.txt', ''):
        with pytest.raises(SourceVerificationError):
            resolve_verified_source_path(bad_key)


def test_real_corpus_check11_prior_and_closed_policy_validation(tmp_path: Path) -> None:
    """两批实库检查 11 抽样先验 + 真实有效/失效政策验证（若容器挂载 data/migration）。"""
    bj_jsonl = Path('data/migration/beijing_2027_batch/files.jsonl')
    bj_root = Path('data/migration/beijing_2027_batch/raw_files')
    pi_jsonl = Path('data/migration/pi_export_20261211/files.jsonl')
    pi_root = Path('data/migration/pi_export_20261211/files')
    if not (bj_jsonl.is_file() and pi_jsonl.is_file()):
        pytest.skip('离线数据包未挂载至测试容器')

    # beijing_2027_batch：全部 21 份文件（HTML + PDF）逐字一致
    bj_rows = [json.loads(l) for l in bj_jsonl.read_text('utf-8').splitlines() if l.strip()]
    assert len(bj_rows) == 21
    for r in bj_rows:
        raw, kind, ext = read_verified(r['storage_key'], r['sha256'], roots=[('bj27', bj_root)])
        assert kind == 'bj27'
        assert extract_text_bj27(raw, ext) == r['extracted_text']

    # pi_export_20261211：抽样 .txt / .docx / .html 逐字一致
    pi_rows = [json.loads(l) for l in pi_jsonl.read_text('utf-8').splitlines() if l.strip()]
    checked_exts = set()
    for r in pi_rows:
        if r.get('parse_status') != 'parsed':
            continue
        ext = Path(r['storage_key']).suffix.lower()
        if ext in ('.txt', '.docx', '.html') and ext not in checked_exts:
            raw, kind, got_ext = read_verified(r['storage_key'], r['sha256'], roots=[('legacy', pi_root)])
            assert kind == 'legacy'
            assert extract_text_legacy(raw, got_ext) == r['extracted_text']
            checked_exts.add(ext)
    assert checked_exts == {'.txt', '.docx', '.html'}
