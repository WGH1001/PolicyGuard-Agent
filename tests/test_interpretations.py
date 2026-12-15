# -*- coding: utf-8 -*-
"""C5 · 政策详情、解读读写分离、link_only 拦截、无 Key 503、复核 RBAC/状态机与迁移幂等测试。"""
from __future__ import annotations

import json
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

from backend import models as m
from backend.services.interpretation import generate_interpretation, get_interpretation
from core.citation_gate import INTERPRETATION_SECTIONS
from core.text_normalize import extract_text_legacy, sha256_bytes, sha256_text
from scripts.migrate_c5_interpretation import migrate as migrate_c5


def _seed_c5_data(session_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    storage = tmp_path / 'c5_storage'
    storage.mkdir(parents=True)
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage))
    monkeypatch.setenv('PI_DATA_ROOT', str(tmp_path / 'no_data'))

    txt = '第一条 本办法支持北京市软件企业创新发展，申报主体应当诚实守信。\n第二条 具体执行以官方最新通知为准。'
    rel_key = 'policies/POL-FULL-1/body.txt'
    fp = storage / rel_key
    fp.parent.mkdir(parents=True, exist_ok=True)
    raw = txt.encode('utf-8')
    fp.write_bytes(raw)
    fsha = sha256_bytes(raw)
    ext_txt = extract_text_legacy(raw, '.txt')
    split_idx = ext_txt.index('\n')

    with session_factory() as s:
        s.merge(m.Region(region_code='000000', region_name='全国', level='national'))
        s.merge(m.Region(region_code='110000', region_name='北京市', parent_code='000000', level='provincial'))
        s.merge(m.Industry(industry_code='I', industry_name='信息传输', is_selectable=False))
        s.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', parent_code='I', is_selectable=True))
        s.merge(m.Policy(
            policy_id='POL-FULL-1', title='北京市软件创新办法', issuer='北京市经信局',
            policy_type='研发创新', region_code='110000', region_name='北京市', status='active',
            source_url='https://www.beijing.gov.cn/full1',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text=ext_txt, raw_text_available=True, raw_text_sha256=sha256_text(ext_txt),
        ))
        s.merge(m.Policy(
            policy_id='POL-LINK-1', title='仅外链政策', issuer='某部门',
            policy_type='资质认定', region_code='110000', region_name='北京市', status='active',
            source_url='https://www.beijing.gov.cn/link1',
            content_status='link_only', body_status_label='正文待补充（仅外链）',
            auto_interpretation_enabled=False, raw_text=None, raw_text_available=False,
        ))
        s.flush()
        s.merge(m.PolicyFile(
            file_id='F-FULL-1', policy_id='POL-FULL-1', role='body', storage_key=rel_key,
            sha256=fsha, extracted_sha256=fsha, extracted_text=ext_txt,
            mime_type='text/plain', parse_status='parsed', origin='legacy',
            source_url='https://www.beijing.gov.cn/full1-file',
        ))
        s.flush()
        s.merge(m.PolicyClause(
            clause_id='CL-FULL-1', policy_id='POL-FULL-1', file_id='F-FULL-1', seq=1, clause_no='第一条',
            char_start=0, char_end=split_idx, text=ext_txt[:split_idx], source_sha256=fsha,
        ))
        s.commit()

    return ext_txt[:split_idx], split_idx


def _build_draft_sections(quote: str, end: int) -> list[dict]:
    return [
        {
            'section': name,
            'content': quote,
            'citations': [{'clause_id': 'CL-FULL-1', 'char_start': 0, 'char_end': end, 'quote': quote}],
        }
        for name in INTERPRETATION_SECTIONS
    ]


def test_migration_script_idempotent_sqlite(tmp_path: Path) -> None:
    db_url = f'sqlite:///{(tmp_path / "mig_c5.db").as_posix()}'
    r1 = migrate_c5(db_url)
    r2 = migrate_c5(db_url)
    assert r2['added_columns'] == []
    assert r2['added_indexes'] == []
    assert isinstance(r1['added_columns'], list)


def test_policy_detail_no_profile_link_only_guard_and_no_key_503(
    client, session_factory, admin_token, auth_headers, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_c5_data(session_factory, tmp_path, monkeypatch)
    ah = auth_headers(admin_token)
    monkeypatch.delenv('PRIVATE_API_KEY', raising=False)

    # 无激活企业时，GET /api/policies/{id} 仍正常返回 200
    detail = client.get('/api/policies/POL-FULL-1', headers=ah)
    assert detail.status_code == 200, detail.text
    assert detail.json()['title'] == '北京市软件创新办法'
    assert len(detail.json()['clauses']) == 1

    # 无激活企业时，读解读返回 404 no_active_enterprise
    miss = client.get('/api/policies/POL-FULL-1/interpretation', headers=ah)
    assert miss.status_code == 404
    assert miss.json()['detail']['code'] == 'no_active_enterprise'

    # tenant_id 注入 -> 422
    inj = client.get('/api/policies/POL-FULL-1/interpretation?tenant_id=999', headers=ah)
    assert inj.status_code == 422
    assert inj.json()['detail']['code'] == 'tenant_id_not_allowed'

    # 36 篇 link_only 政策：读返回 unavailable，生返回 409 policy_not_interpretable
    unavail = client.get('/api/policies/POL-LINK-1/interpretation', headers=ah)
    assert unavail.status_code == 200
    assert unavail.json()['status'] == 'unavailable'
    assert unavail.json()['auto_interpretation_enabled'] is False
    gen_link = client.post('/api/policies/POL-LINK-1/interpretation/generate', json={}, headers=ah)
    assert gen_link.status_code == 409
    assert gen_link.json()['detail']['code'] == 'policy_not_interpretable'

    # 建未确认画像 -> 409 profile_not_confirmed
    ent = client.post('/api/enterprises', json={'name': '画像测试企业'}, headers=ah).json()
    client.post(f"/api/enterprises/{ent['id']}/activate", headers=ah)
    unconf = client.get('/api/policies/POL-FULL-1/interpretation', headers=ah)
    assert unconf.status_code == 409
    assert unconf.json()['detail']['code'] == 'profile_not_confirmed'

    # 确认画像后：读返回 absent，无 Key 生成返回 503 llm_not_configured
    client.post(
        f"/api/enterprises/{ent['id']}/profile/confirm",
        json={'region_code': '110000', 'industry_code': 'I65'},
        headers=ah,
    )
    absent = client.get('/api/policies/POL-FULL-1/interpretation', headers=ah)
    assert absent.status_code == 200
    assert absent.json()['status'] == 'absent'

    no_key = client.post('/api/policies/POL-FULL-1/interpretation/generate', json={}, headers=ah)
    assert no_key.status_code == 503
    assert no_key.json()['detail']['code'] == 'llm_not_configured'


def test_generate_review_rbac_hard_error_guard_and_revise_lifecycle(
    client, session_factory, admin_token, reviewer_token, reader_token, auth_headers,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    quote, end = _seed_c5_data(session_factory, tmp_path, monkeypatch)
    ah = auth_headers(admin_token)
    rh = auth_headers(reviewer_token)
    uh = auth_headers(reader_token)

    ent = client.post('/api/enterprises', json={'name': '闭环测试企业'}, headers=ah).json()
    client.post(f"/api/enterprises/{ent['id']}/activate", headers=ah)
    client.post(
        f"/api/enterprises/{ent['id']}/profile/confirm",
        json={'region_code': '110000', 'industry_code': 'I65'},
        headers=ah,
    )

    # Mock LLM 产出带 quote_mismatch 硬错误的草稿 -> 落 pending_review 并入队
    bad_sections = _build_draft_sections(quote, end)
    bad_sections[0]['citations'][0]['quote'] = quote.replace('软件', '硬件')
    bad_mock = SimpleNamespace(chat=lambda *a, **kw: SimpleNamespace(content=json.dumps({'sections': bad_sections}, ensure_ascii=False)))

    with session_factory() as s:
        tid = s.query(m.Tenant).filter_by(code='policyguard').first().id
        gen_bad = generate_interpretation(s, tid, 'POL-FULL-1', actor={'sub': 'admin', 'role': 'admin'}, llm_client=bad_mock)
        s.commit()
    assert gen_bad['status'] == 'pending_review'
    review_code = gen_bad['review_code']
    assert review_code

    # reader 访问 /api/reviews* -> 403 reviewer_required
    assert client.get('/api/reviews', headers=uh).status_code == 403
    assert client.get(f'/api/reviews/{review_code}', headers=uh).status_code == 403
    assert client.post(f'/api/reviews/{review_code}/decision', json={'action': 'reject'}, headers=uh).status_code == 403

    # reviewer 查看队列与详情
    q_resp = client.get('/api/reviews', headers=rh)
    assert q_resp.status_code == 200
    assert q_resp.json()['pending_count'] == 1

    # 硬错误直接 approve -> 409 review_hard_error_blocks_approve
    blocked = client.post(f'/api/reviews/{review_code}/decision', json={'action': 'approve'}, headers=rh)
    assert blocked.status_code == 409
    assert blocked.json()['detail']['code'] == 'review_hard_error_blocks_approve'

    # request_revision -> needs_revision
    req_rev = client.post(
        f'/api/reviews/{review_code}/decision',
        json={'action': 'request_revision', 'note': '请修正逐字引用'},
        headers=rh,
    )
    assert req_rev.status_code == 200
    assert req_rev.json()['review']['status'] == 'needs_revision'

    # revise 仍含错误 -> 422 citation_gate_failed
    rev_fail = client.post(
        f'/api/reviews/{review_code}/decision',
        json={'action': 'revise', 'revised_payload': {'sections': bad_sections}},
        headers=rh,
    )
    assert rev_fail.status_code == 422
    assert rev_fail.json()['detail']['code'] == 'citation_gate_failed'

    # revise 修正后通过 -> approved 并发布解读
    good_sections = _build_draft_sections(quote, end)
    rev_ok = client.post(
        f'/api/reviews/{review_code}/decision',
        json={'action': 'revise', 'revised_payload': {'sections': good_sections}, 'note': '已修正逐字引用'},
        headers=rh,
    )
    assert rev_ok.status_code == 200, rev_ok.text
    assert rev_ok.json()['review']['status'] == 'approved'
    assert len(rev_ok.json()['review']['history']) == 3  # 只追加

    # 终态不可重开 -> 409 invalid_review_transition
    reopen = client.post(f'/api/reviews/{review_code}/decision', json={'action': 'reject'}, headers=rh)
    assert reopen.status_code == 409
    assert reopen.json()['detail']['code'] == 'invalid_review_transition'

    # 读路径 <2s 且不暴露 model_env / model_name
    t0 = time.perf_counter()
    pub_resp = client.get('/api/policies/POL-FULL-1/interpretation', headers=ah)
    elapsed = time.perf_counter() - t0
    assert pub_resp.status_code == 200
    assert elapsed < 2.0
    body = pub_resp.json()
    assert body['status'] == 'published'
    assert 'model_env' not in body
    assert 'model_name' not in body


def test_c5_modules_have_no_print_or_demo_tenant() -> None:
    targets = [
        Path('core/text_normalize.py'),
        Path('core/citation_gate.py'),
        Path('backend/services/interpretation.py'),
        Path('backend/services/review.py'),
        Path('backend/routers/interpretations.py'),
        Path('backend/routers/reviews.py'),
    ]
    for p in targets:
        text = p.read_text(encoding='utf-8')
        assert 'print(' not in text, f'{p} contains print('
        assert 'DEMO_TENANT' not in text, f'{p} contains DEMO_TENANT'
