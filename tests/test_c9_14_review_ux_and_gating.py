# -*- coding: utf-8 -*-
"""C9.14 · 政策解读分级发布、旧待审单自动收口与复核台可视化重构专项测试（100% 离线）。"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from backend import models as m
from backend.services.interpretation import generate_interpretation
from core.citation_gate import (
    INTERPRETATION_SECTIONS,
    REVIEW_TYPE_CITATION_FAILED,
    validate_citations,
)
from core.interfaces import LLMResponse
from core.text_normalize import sha256_text

ROOT = Path(__file__).resolve().parents[1]


def _seed_c914_fixture(session_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    storage = tmp_path / 'storage'
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage))
    monkeypatch.setenv('PI_DATA_ROOT', str(storage))

    clause_text = (
        '第一条 北京市支持软件与网络安全企业开展技术创新，'
        '单个项目最高补助200万元，申报截止日期为2027年06月30日。'
    )
    rel_key = 'policies/POL-C914-1/body.txt'
    raw_path = storage / rel_key
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = clause_text.encode('utf-8')
    raw_path.write_bytes(raw_bytes)
    file_sha = hashlib.sha256(raw_bytes).hexdigest()
    now = datetime.now()

    with session_factory() as s:
        if s.get(m.Tenant, 2) is None:
            s.add(m.Tenant(id=2, code='other_c914', name='对比租户'))
        if s.get(m.Region, '110000') is None:
            s.add(m.Region(region_code='110000', region_name='北京市', level='provincial'))
        if s.get(m.Industry, 'I65') is None:
            s.add(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', is_selectable=True))
        s.flush()

        ent = m.Enterprise(
            tenant_id=1,
            name='北京智安测试科技公司',
            region_code='110000',
            industry_code='I65',
            profile_status='confirmed',
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        s.add(ent)
        s.flush()
        prof = m.EnterpriseProfile(
            tenant_id=1,
            enterprise_id=ent.id,
            region_code='110000',
            industry_code='I65',
            scale='中小企业',
            policy_types=['财政补贴'],
            qualifications=['高新技术企业'],
            keywords=['网络安全'],
            confirmed_at=now,
            updated_at=now,
        )
        s.add(prof)
        s.flush()

        pol = m.Policy(
            policy_id='POL-C914-1',
            title='北京市软件与网络安全技术创新补贴办法（测试）',
            issuer='北京市科委',
            document_no='京科发〔2027〕14号',
            policy_type='财政补贴',
            region_code='110000',
            region_name='北京市',
            status='active',
            content_status='full_text',
            auto_interpretation_enabled=True,
            raw_text=clause_text,
            raw_text_available=True,
            raw_text_sha256=sha256_text(clause_text),
            source_url='https://kw.beijing.gov.cn/c914',
        )
        s.add(pol)
        s.flush()
        pf = m.PolicyFile(
            file_id='FILE-C914-1',
            policy_id='POL-C914-1',
            role='body',
            storage_key=rel_key,
            sha256=file_sha,
            extracted_sha256=file_sha,
            extracted_text=clause_text,
            mime_type='text/plain',
            parse_status='parsed',
            origin='legacy',
            source_url='https://kw.beijing.gov.cn/c914',
        )
        s.add(pf)
        s.flush()
        cl = m.PolicyClause(
            clause_id='CL-C914-1',
            policy_id='POL-C914-1',
            file_id='FILE-C914-1',
            seq=1,
            clause_no='第一条',
            char_start=0,
            char_end=len(clause_text),
            text=clause_text,
            source_sha256=file_sha,
        )
        s.add(cl)
        s.commit()
        return {
            'tenant_id': 1,
            'enterprise_id': ent.id,
            'profile_id': prof.id,
            'policy_id': 'POL-C914-1',
            'clause_id': 'CL-C914-1',
            'clause_text': clause_text,
        }


def _sections_with_soft_warning(clause_id: str, quote: str, *, bad_quote: bool = False) -> list[dict]:
    """构造五段解读：正文含总结句+数字/日期（触发 fact_semantics_uncertain），可选注入 quote_mismatch 硬错误。"""
    cite = {
        'clause_id': clause_id,
        'char_start': 0,
        'char_end': len(quote),
        'quote': ('被篡改的引文切片' if bad_quote else quote),
    }
    return [
        {
            'section': name,
            'content': f'{name}总结：本政策支持最高补助200万元，截止2027年06月30日。',
            'citations': [dict(cite)],
        }
        for name in INTERPRETATION_SECTIONS
    ]


def test_tiered_gating_soft_hint_publishes_and_hard_error_still_blocks(
    session_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    meta = _seed_c914_fixture(session_factory, tmp_path, monkeypatch)
    soft_sections = _sections_with_soft_warning(meta['clause_id'], meta['clause_text'], bad_quote=False)

    # 1) 纯软提示（fact_semantics_uncertain，无硬错误）-> publishable=True、auto_checked、不入人工复核队列
    with session_factory() as s:
        res_soft = validate_citations(
            s,
            meta['tenant_id'],
            {
                'policy_id': meta['policy_id'],
                'profile_id': meta['profile_id'],
                'sections': soft_sections,
            },
            enqueue_review=True,
            enterprise_id=meta['enterprise_id'],
        )
        assert res_soft['publishable'] is True
        assert res_soft['review_status'] == 'auto_checked'
        assert res_soft['review_code'] is None
        assert any(e['code'] == 'fact_semantics_uncertain' for e in res_soft['errors'])
        assert len(res_soft['facts']) > 0
        assert all(f['semantic_verified'] is False for f in res_soft['facts'])
        assert s.query(m.PolicyReviewTask).count() == 0

    # 2) 存在硬错误（quote_mismatch）-> publishable=False、needs_human_review、创建 pending 复核单
    hard_sections = _sections_with_soft_warning(meta['clause_id'], meta['clause_text'], bad_quote=True)
    with session_factory() as s:
        res_hard = validate_citations(
            s,
            meta['tenant_id'],
            {
                'policy_id': meta['policy_id'],
                'profile_id': meta['profile_id'],
                'sections': hard_sections,
            },
            enqueue_review=True,
            enterprise_id=meta['enterprise_id'],
        )
        s.commit()
        assert res_hard['publishable'] is False
        assert res_hard['review_status'] == 'needs_human_review'
        assert res_hard['review_code'] is not None
        assert any(e['code'] == 'quote_mismatch' for e in res_hard['errors'])
        assert s.query(m.PolicyReviewTask).filter_by(status='pending').count() == 1


def test_revise_retains_soft_hints_and_legacy_soft_pending_approves_directly(
    client, session_factory, reviewer_token, admin_token, auth_headers, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    meta = _seed_c914_fixture(session_factory, tmp_path, monkeypatch)
    rh = auth_headers(reviewer_token)
    ah = auth_headers(admin_token)
    actor = {'sub': 'admin', 'role': 'admin', 'uid': 1, 'tenant_id': 1}

    # 1) 生成含硬错误的解读 -> 落 pending_review 并入队
    bad_sections = _sections_with_soft_warning(meta['clause_id'], meta['clause_text'], bad_quote=True)
    fake_bad_llm = SimpleNamespace(
        chat=lambda *a, **kw: LLMResponse(
            content=json.dumps({'sections': bad_sections}, ensure_ascii=False),
            model='mock_client',
            prompt_tokens=100,
            completion_tokens=50,
        )
    )
    with session_factory() as s:
        gen_bad = generate_interpretation(
            s, meta['tenant_id'], meta['policy_id'], actor=actor, llm_client=fake_bad_llm
        )
        s.commit()
    assert gen_bad['status'] == 'pending_review'
    review_code = gen_bad['review_code']
    assert review_code is not None

    # 硬错误仍禁止直接 approve -> 409
    blk = client.post(f'/api/reviews/{review_code}/decision', json={'action': 'approve'}, headers=rh)
    assert blk.status_code == 409
    assert blk.json()['detail']['code'] == 'review_hard_error_blocks_approve'

    # 2) revise 修正硬错误后仍含 fact_semantics_uncertain 软提示 -> 返回 200 发布且保留软提示 errors
    soft_sections = _sections_with_soft_warning(meta['clause_id'], meta['clause_text'], bad_quote=False)
    rev_ok = client.post(
        f'/api/reviews/{review_code}/decision',
        json={
            'action': 'revise',
            'revised_payload': {'sections': soft_sections},
            'note': '已一键对齐原文切片',
        },
        headers=rh,
    )
    assert rev_ok.status_code == 200, rev_ok.text
    rev_body = rev_ok.json()
    assert rev_body['publishable'] is True
    assert rev_body['review']['status'] == 'approved'
    assert any(e['code'] == 'fact_semantics_uncertain' for e in rev_body['errors'])

    # 详情读路径返回 published 且携带软提示 errors 供温和提醒条使用
    interp_resp = client.get(f"/api/policies/{meta['policy_id']}/interpretation", headers=ah)
    assert interp_resp.status_code == 200
    interp_data = interp_resp.json()
    assert interp_data['status'] == 'published'
    assert any(e['code'] == 'fact_semantics_uncertain' for e in interp_data['errors'])

    # 3) 历史存量纯软提示 pending 待审单 -> 可直接 approve 发布
    soft_errs = [{'code': 'fact_semantics_uncertain', 'message': '语义待核', 'section': '一句话结论', 'token': '200万元'}]
    with session_factory() as s:
        legacy_interp = m.PolicyInterpretation(
            tenant_id=1,
            enterprise_id=meta['enterprise_id'],
            policy_id=meta['policy_id'],
            policy_version='v-legacy',
            status='pending_review',
            is_current=False,
            sections=soft_sections,
            citations=[],
            facts=[],
            errors=soft_errs,
            review_code='REV-CITE-LEGACY-SOFT',
            created_by='admin',
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )
        s.add(legacy_interp)
        s.flush()
        s.add(m.PolicyReviewTask(
            review_code='REV-CITE-LEGACY-SOFT',
            policy_id=meta['policy_id'],
            review_type=REVIEW_TYPE_CITATION_FAILED,
            risk_level='high',
            status='pending',
            reason=json.dumps(soft_errs, ensure_ascii=False),
            summary={'policy_id': meta['policy_id'], 'profile_id': meta['profile_id'], 'sections': soft_sections},
            interpretation_id=legacy_interp.id,
            tenant_id=1,
            enterprise_id=meta['enterprise_id'],
            history=[],
        ))
        s.commit()

    appr = client.post(
        '/api/reviews/REV-CITE-LEGACY-SOFT/decision',
        json={'action': 'approve', 'note': '仅语义待核，核对通过'},
        headers=rh,
    )
    assert appr.status_code == 200, appr.text
    assert appr.json()['review']['status'] == 'approved'
    assert appr.json()['publishable'] is True


def test_regenerate_auto_publish_resolves_stale_pending_tasks_append_only(
    session_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    meta = _seed_c914_fixture(session_factory, tmp_path, monkeypatch)
    actor = {'sub': 'reviewer', 'role': 'reviewer', 'uid': 2, 'tenant_id': 1}
    bad_sections = _sections_with_soft_warning(meta['clause_id'], meta['clause_text'], bad_quote=True)
    soft_sections = _sections_with_soft_warning(meta['clause_id'], meta['clause_text'], bad_quote=False)

    # 先造一条本租户 pending 复核单 + 一条他租户 pending 复核单（验证租户隔离不被误关）
    with session_factory() as s:
        t_own = m.PolicyReviewTask(
            review_code='REV-CITE-OWN-STALE',
            policy_id=meta['policy_id'],
            review_type=REVIEW_TYPE_CITATION_FAILED,
            risk_level='high',
            status='needs_revision',
            reason=json.dumps([{'code': 'quote_mismatch', 'message': '偏差'}], ensure_ascii=False),
            summary={'sections': bad_sections},
            tenant_id=1,
            enterprise_id=meta['enterprise_id'],
            history=[{'at': '2026-12-21T10:00:00', 'actor': 'reviewer', 'action': 'request_revision', 'from_status': 'pending', 'to_status': 'needs_revision'}],
        )
        t_other_tenant = m.PolicyReviewTask(
            review_code='REV-CITE-OTHER-TENANT',
            policy_id=meta['policy_id'],
            review_type=REVIEW_TYPE_CITATION_FAILED,
            risk_level='high',
            status='pending',
            reason=json.dumps([{'code': 'quote_mismatch', 'message': '偏差'}], ensure_ascii=False),
            summary={'sections': bad_sections},
            tenant_id=2,
            history=[],
        )
        s.add_all([t_own, t_other_tenant])
        s.commit()

    # AI 重新生成仅含软提示 -> 自动发布，并同步把本租户旧单收口为 approved（只追加历史、绝不删单）
    fake_good_llm = SimpleNamespace(
        chat=lambda *a, **kw: LLMResponse(
            content=json.dumps({'sections': soft_sections}, ensure_ascii=False),
            model='mock_client',
            prompt_tokens=120,
            completion_tokens=60,
        )
    )
    with session_factory() as s:
        res = generate_interpretation(
            s, meta['tenant_id'], meta['policy_id'], actor=actor, llm_client=fake_good_llm
        )
        s.commit()
        assert res['status'] == 'published'
        assert res['review_code'] is None
        assert any(e['code'] == 'fact_semantics_uncertain' for e in res['errors'])

        own_row = s.query(m.PolicyReviewTask).filter_by(review_code='REV-CITE-OWN-STALE').first()
        other_row = s.query(m.PolicyReviewTask).filter_by(review_code='REV-CITE-OTHER-TENANT').first()
        assert own_row is not None
        assert own_row.status == 'approved'
        assert own_row.resolved_at is not None
        assert own_row.resolved_by == 'reviewer'
        assert len(own_row.history) == 2
        assert own_row.history[-1]['action'] == 'auto_resolved_by_regenerate'
        assert own_row.history[-1]['from_status'] == 'needs_revision'
        assert own_row.history[-1]['to_status'] == 'approved'
        # 其他租户待审单不受影响
        assert other_row is not None and other_row.status == 'pending'


def test_c9_14_frontend_source_gates() -> None:
    review_vue = (ROOT / 'frontend' / 'src' / 'views' / 'AdminReviewView.vue').read_text(encoding='utf-8')
    detail_vue = (ROOT / 'frontend' / 'src' / 'views' / 'PolicyDetailView.vue').read_text(encoding='utf-8')

    # AdminReviewView.vue：彻底去 JSON 与英文错误码 + 保留可视化能力与既有锚点
    assert 'reviseJsonText' not in review_vue
    assert re.search(r'<el-tag[^>]*>\s*\{\{\s*err\.code\s*\}\}\s*</el-tag>', review_vue) is None
    assert '适用对象与地区' not in review_vue

    for marker in (
        '一句话结论',
        '谁可能受影响',
        '关键条件与时间',
        '下一步建议',
        '原文出处',
        '一键对齐原文',
        '保存修改并重检',
        'AI 重新生成解读',
        '仅语义待核（可直接通过）',
        '需修正引文',
        '涉及内容',
        '查看政策详情 →',
        'route.query.review_id',
        'formatReadableTime',
    ):
        assert marker in review_vue, f'AdminReviewView.vue 缺失预期文案/锚点: {marker}'

    # PolicyDetailView.vue：已发布解读软提示温和提醒条
    assert 'fact_semantics_uncertain' in detail_vue
    assert '机器已核验字面出处' in detail_vue
    assert 'softHintCount' in detail_vue
