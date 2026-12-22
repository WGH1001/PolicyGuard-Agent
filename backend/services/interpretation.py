# -*- coding: utf-8 -*-
"""C5 · 政策详情与五段式解读服务（读写彻底分离、inner 模型脱敏调用、强制过闸门）。

铁律：
1. 读路径 get_interpretation 仅查本政策最新解读与轻量 policy_version 摘要，
   严禁扫描全库条款、计算 contrast/evidence_hints 或调用大模型；
2. 生成路径第一关必须调用 policy_guard.assert_auto_interpretable()，拦截 36 篇 link_only；
3. 只能走公司 inner 网关（config/models.yaml + STRICT_INNER_MODEL_ONLY），无 Key 明报 503；
4. 所有草稿必须经 core/citation_gate.validate_citations()，存在硬错误必落 pending_review 并入复核队列；仅含 fact_semantics_uncertain 软提示时直接发布并保留软提示供详情页温和提醒；
5. 返回给用户的字典严禁包含 model_env / model_name。
"""
from __future__ import annotations

from datetime import datetime
import json
import os
import re
import time
from typing import Any, Optional

from sqlalchemy.orm import Session

from backend.models import (
    AuditLog,
    Enterprise,
    EnterpriseProfile,
    Policy,
    PolicyClause,
    PolicyFile,
    PolicyIndustry,
    PolicyInterpretation,
    PolicyReviewTask,
)
from backend.services.enterprise import EnterpriseServiceError
from backend.services.llm_usage import attach_llm_usage_hook, record_usage_fallback
from backend.services.notifications import (
    notify_by_username_safe,
    notify_review_enqueued_safe,
)
from backend.services.policy_guard import (
    LINK_ONLY_LABEL,
    PolicyNotInterpretableError,
    assert_auto_interpretable,
    can_auto_interpret,
)
from core.citation_gate import (
    INTERPRETATION_SECTIONS,
    REVIEW_TYPE_CITATION_FAILED,
    validate_citations,
)
from core.llm_gateway import get_llm_client
from core.privacy_sanitizer import sanitize_chat_messages
from core.text_normalize import compute_policy_version, sha256_text

DISCLAIMER_TEXT = '仅展示基于政策原文的预检解读，不构成申报资格认定，不承诺申报通过，不替代官方审核。'
_JSON_FENCE_RE = re.compile(r'```(?:json)?\s*([\s\S]*?)```', re.IGNORECASE)
_MAX_PROMPT_CLAUSES = 30
_MAX_PROMPT_CHARS = 12000


def _policy_version_for(session: Session, policy: Policy) -> str:
    """只查当前政策自己的文件 SHA 与条款摘要，绝不扫描其他政策。"""
    file_rows = (
        session.query(PolicyFile.file_id, PolicyFile.sha256, PolicyFile.extracted_sha256)
        .filter(PolicyFile.policy_id == policy.policy_id)
        .all()
    )
    clause_rows = (
        session.query(PolicyClause.clause_id, PolicyClause.seq, PolicyClause.source_sha256)
        .filter(PolicyClause.policy_id == policy.policy_id)
        .order_by(PolicyClause.seq.asc())
        .all()
    )
    digest_input = ';'.join(f'{cid}:{seq}:{sha or ""}' for cid, seq, sha in clause_rows)
    clause_digest = sha256_text(digest_input)[:16] if clause_rows else ''
    return compute_policy_version(
        policy,
        [(r[0], r[1], r[2]) for r in file_rows],
        len(clause_rows),
        clause_digest,
    )


def _resolve_target_profile(
    session: Session,
    tenant_id: int,
    profile_id: Optional[int] = None,
    *,
    require_confirmed: bool = True,
) -> tuple[Enterprise, EnterpriseProfile]:
    tid = int(tenant_id)
    if profile_id is not None:
        prof = (
            session.query(EnterpriseProfile)
            .filter(EnterpriseProfile.id == int(profile_id), EnterpriseProfile.tenant_id == tid)
            .first()
        )
        if prof is None:
            raise EnterpriseServiceError(404, 'enterprise_not_found', '企业画像不存在')
        ent = (
            session.query(Enterprise)
            .filter(
                Enterprise.id == prof.enterprise_id,
                Enterprise.tenant_id == tid,
                Enterprise.archived_at.is_(None),
            )
            .first()
        )
        if ent is None:
            raise EnterpriseServiceError(404, 'enterprise_not_found', '企业画像不存在或已归档')
    else:
        ent = (
            session.query(Enterprise)
            .filter(
                Enterprise.tenant_id == tid,
                Enterprise.is_active.is_(True),
                Enterprise.archived_at.is_(None),
            )
            .first()
        )
        if ent is None:
            raise EnterpriseServiceError(404, 'no_active_enterprise', '当前租户尚未激活任何企业画像')
        prof = (
            session.query(EnterpriseProfile)
            .filter(EnterpriseProfile.enterprise_id == ent.id, EnterpriseProfile.tenant_id == tid)
            .first()
        )
        if prof is None:
            raise EnterpriseServiceError(404, 'no_active_enterprise', '当前激活企业尚未建立画像')

    if require_confirmed and ent.profile_status != 'confirmed':
        raise EnterpriseServiceError(409, 'profile_not_confirmed', '请先确认当前企业画像后再查看或生成解读')
    return ent, prof


def get_policy_detail(session: Session, policy_id: str) -> dict[str, Any]:
    """轻量政策详情（不依赖激活企业或已确认画像）。"""
    policy = session.get(Policy, policy_id)
    if policy is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '政策不存在')

    policy_status = (policy.status or 'active').strip() or 'active'
    is_non_active = policy_status not in ('', 'active')

    file_rows = (
        session.query(PolicyFile)
        .filter(PolicyFile.policy_id == policy.policy_id)
        .order_by(PolicyFile.file_id.asc())
        .all()
    )
    clause_rows = (
        session.query(PolicyClause)
        .filter(PolicyClause.policy_id == policy.policy_id)
        .order_by(PolicyClause.seq.asc())
        .all()
    )
    ind_rows = (
        session.query(PolicyIndustry.industry_name, PolicyIndustry.industry_code)
        .filter(PolicyIndustry.policy_id == policy.policy_id)
        .all()
    )
    digest_input = ';'.join(f'{c.clause_id}:{c.seq}:{c.source_sha256 or ""}' for c in clause_rows)
    version = compute_policy_version(
        policy,
        [(f.file_id, f.sha256, f.extracted_sha256) for f in file_rows],
        len(clause_rows),
        sha256_text(digest_input)[:16] if clause_rows else '',
    )

    is_link_only = policy.content_status == 'link_only'
    return {
        'policy_id': policy.policy_id,
        'title': policy.title,
        'issuer': policy.issuer,
        'document_no': policy.document_no,
        'policy_type': policy.policy_type,
        'region_code': policy.region_code,
        'region_name': policy.region_name,
        'source_url': policy.source_url,
        'published_at': policy.published_at,
        'effective_from': policy.effective_from,
        'effective_to': policy.effective_to,
        'deadline': policy.deadline,
        'status': policy_status,
        'is_non_active': is_non_active,
        'content_status': policy.content_status,
        'body_status_label': policy.body_status_label or (LINK_ONLY_LABEL if is_link_only else None),
        'auto_interpretation_enabled': bool(can_auto_interpret(policy)),
        'policy_version': version,
        'raw_text': None if is_link_only else policy.raw_text,
        'files': [
            {
                'file_id': f.file_id,
                'role': f.role,
                'mime_type': f.mime_type,
                'parse_status': f.parse_status,
                'source_url': f.source_url,
                'extracted_text': None if is_link_only else f.extracted_text,
            }
            for f in file_rows
        ],
        'clauses': [
            {
                'clause_id': cl.clause_id,
                'file_id': cl.file_id,
                'seq': int(cl.seq),
                'clause_no': cl.clause_no,
                'char_start': int(cl.char_start),
                'char_end': int(cl.char_end),
                'text': cl.text,
                'page_no': cl.page_no,
                'path': cl.path,
            }
            for cl in clause_rows
        ],
        'industries': [name or code for name, code in ind_rows],
        'disclaimer': DISCLAIMER_TEXT,
    }


def _base_interp_response(policy: Policy, policy_version: str, elapsed_ms: int) -> dict[str, Any]:
    policy_status = (policy.status or 'active').strip() or 'active'
    is_link_only = policy.content_status == 'link_only'
    return {
        'policy_id': policy.policy_id,
        'policy_title': policy.title,
        'policy_status': policy_status,
        'is_non_active': policy_status not in ('', 'active'),
        'content_status': policy.content_status,
        'body_status_label': policy.body_status_label or (LINK_ONLY_LABEL if is_link_only else None),
        'auto_interpretation_enabled': bool(can_auto_interpret(policy)),
        'policy_version': policy_version,
        'status': 'absent',
        'stale': False,
        'sections': [],
        'citations': [],
        'facts': [],
        'errors': [],
        'review_code': None,
        'published_at': None,
        'updated_at': None,
        'elapsed_ms': elapsed_ms,
        'disclaimer': DISCLAIMER_TEXT,
    }


def get_interpretation(
    session: Session,
    tenant_id: int,
    policy_id: str,
    *,
    profile_id: Optional[int] = None,
) -> dict[str, Any]:
    """纯读解读接口（<2s，不扫全库、不调模型）。"""
    t0 = time.perf_counter()
    policy = session.get(Policy, policy_id)
    if policy is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '政策不存在')

    version = _policy_version_for(session, policy)
    if not can_auto_interpret(policy):
        resp = _base_interp_response(policy, version, int(round((time.perf_counter() - t0) * 1000)))
        resp['status'] = 'unavailable'
        resp['content_status'] = 'link_only'
        resp['body_status_label'] = LINK_ONLY_LABEL
        resp['auto_interpretation_enabled'] = False
        return resp

    ent, _prof = _resolve_target_profile(session, tenant_id, profile_id, require_confirmed=True)

    row = (
        session.query(PolicyInterpretation)
        .filter(
            PolicyInterpretation.tenant_id == int(tenant_id),
            PolicyInterpretation.enterprise_id == ent.id,
            PolicyInterpretation.policy_id == policy.policy_id,
            PolicyInterpretation.is_current.is_(True),
        )
        .order_by(PolicyInterpretation.id.desc())
        .first()
    )
    elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
    resp = _base_interp_response(policy, version, elapsed_ms)

    if row is None or row.status in ('rejected', 'superseded'):
        resp['status'] = 'absent'
        return resp

    resp['stale'] = row.policy_version != version
    resp['review_code'] = row.review_code
    resp['published_at'] = row.published_at.isoformat() if row.published_at else None
    resp['updated_at'] = row.updated_at.isoformat() if row.updated_at else None

    if row.status == 'published':
        resp['status'] = 'published'
        resp['sections'] = list(row.sections or [])
        resp['citations'] = list(row.citations or [])
        resp['facts'] = list(row.facts or [])
        resp['errors'] = list(row.errors or [])
        return resp

    # pending_review：不暴露未经复核通过的草稿正文给前台
    resp['status'] = 'pending_review'
    resp['errors'] = list(row.errors or [])
    resp['facts'] = list(row.facts or [])
    return resp


def _build_generation_messages(
    policy: Policy,
    ent: Enterprise,
    prof: EnterpriseProfile,
    clauses: list[PolicyClause],
) -> list[dict[str, str]]:
    policy_status = (policy.status or 'active').strip() or 'active'
    status_hint = ''
    if policy_status not in ('', 'active'):
        status_hint = f'\n重要：本政策当前状态为 {policy_status}（非现行），每一段 content 中必须包含字面标记 [状态:{policy_status}]。'

    selected: list[str] = []
    used = 0
    for cl in clauses[:_MAX_PROMPT_CLAUSES]:
        snippet = (
            f'clause_id={cl.clause_id} | seq={cl.seq} | clause_no={cl.clause_no or f"段{cl.seq}"} | '
            f'char_start={cl.char_start} | char_end={cl.char_end}\n{cl.text}'
        )
        if used + len(snippet) > _MAX_PROMPT_CHARS and selected:
            break
        selected.append(snippet)
        used += len(snippet)

    system_msg = (
        '你是企业政策资质预审助手。请仅依据下方提供的政策条款原文生成严格五段式 JSON 解读。'
        '硬规矩：'
        '1. 不判断企业资格、不承诺申报通过、不替代官方审核；'
        '2. 必须输出合法 JSON 对象，顶层键为 sections（长度固定为 5，section 名称严格依次为：'
        + '、'.join(INTERPRETATION_SECTIONS) + '）；'
        '3. 每段含 section、content（非空中文）、citations（非空数组）；'
        '4. 每条 citation 必须含 clause_id、char_start、char_end、quote，其中 quote 必须是原文逐字切片，'
        '且严格满足 char_start <= char_end 位于对应条款范围内；'
        '5. 严禁编造日期、金额、文号；若正文提及数字/日期/文号，请尽量直接逐字引用原文切片或精确元数据行。'
        + status_hint
    )
    user_msg = (
        f'企业背景（仅用于聚焦相关性，不得下资格结论）：\n'
        f'地区编码={prof.region_code}；行业编码={prof.industry_code}；规模={prof.scale or "未知"}；'
        f'已有资质={",".join(prof.qualifications or []) or "无"}；关键词={",".join(prof.keywords or []) or "无"}\n\n'
        f'政策元数据：\n'
        f'标题={policy.title}\n发文机关={policy.issuer or "未知"}\n文号={policy.document_no or "无"}\n'
        f'状态={policy_status}\n发布日期={policy.published_at or "无"}\n'
        f'生效日期={policy.effective_from or "无"}\n失效日期={policy.effective_to or "无"}\n'
        f'截止日期={policy.deadline or "无"}\n\n'
        f'可用原文条款切片：\n' + '\n---\n'.join(selected)
    )
    return [
        {'role': 'system', 'content': system_msg},
        {'role': 'user', 'content': user_msg},
    ]


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = (raw_text or '').strip()
    if not text:
        raise ValueError('empty_llm_output')
    fence_match = _JSON_FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()
    start = text.find('{')
    end = text.rfind('}')
    if start == -1 or end == -1 or end <= start:
        raise ValueError('no_json_object')
    parsed = json.loads(text[start:end + 1])
    if not isinstance(parsed, dict):
        raise ValueError('json_not_object')
    return parsed


def generate_interpretation(
    session: Session,
    tenant_id: int,
    policy_id: str,
    *,
    profile_id: Optional[int] = None,
    actor: Optional[dict[str, Any]] = None,
    llm_client: Any = None,
) -> dict[str, Any]:
    """生成五段式政策解读：准入守卫 -> 脱敏调 inner 模型 -> 强制过 18 项引用闸门 -> 发布或入复核。"""
    t0 = time.perf_counter()
    policy = session.get(Policy, policy_id)
    if policy is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '政策不存在')

    # 第一关：严格拦截 36 篇仅外链政策
    try:
        assert_auto_interpretable(policy)
    except PolicyNotInterpretableError as exc:
        raise EnterpriseServiceError(409, 'policy_not_interpretable', str(exc)) from exc

    ent, prof = _resolve_target_profile(session, tenant_id, profile_id, require_confirmed=True)

    # 获取 inner 模型客户端（无 Key / 违反 STRICT_INNER_MODEL_ONLY 明确报 503）
    client = llm_client
    model_env: Optional[str] = None
    model_name: Optional[str] = None
    if client is None:
        try:
            client = get_llm_client()
            model_env = os.environ.get('MODEL_ENV', 'prod').strip() or 'prod'
            models_dict = getattr(client, 'models', None)
            if isinstance(models_dict, dict):
                model_name = str(models_dict.get('flagship') or models_dict.get('flash') or '')
        except RuntimeError as exc:
            msg = str(exc)
            if 'STRICT_INNER_MODEL_ONLY' in msg:
                raise EnterpriseServiceError(503, 'strict_inner_policy_blocked', msg) from exc
            raise EnterpriseServiceError(
                503, 'llm_not_configured',
                '内网模型服务未配置（缺少 PRIVATE_API_KEY），无法生成解读。请配置后再试。',
            ) from exc
        except ValueError as exc:
            raise EnterpriseServiceError(503, 'llm_not_configured', str(exc)) from exc
    else:
        model_env = 'test_mock'
        model_name = 'mock_client'

    clauses = (
        session.query(PolicyClause)
        .filter(PolicyClause.policy_id == policy.policy_id)
        .order_by(PolicyClause.seq.asc())
        .all()
    )
    if not clauses:
        raise EnterpriseServiceError(409, 'policy_clauses_missing', '当前政策尚无可用原文条款切片，暂无法生成解读')

    messages = _build_generation_messages(policy, ent, prof, clauses)
    sanitized_messages, _stats = sanitize_chat_messages(messages)

    hook_attached = attach_llm_usage_hook(
        client,
        session,
        tenant_id=int(tenant_id),
        user_id=(actor or {}).get('uid'),
        module='interpretation',
        target_id=policy.policy_id,
    )
    try:
        llm_resp = client.chat(
            sanitized_messages,
            model_tier='flagship',
            reasoning_effort='low',
            temperature=0.1,
        )
    except Exception as exc:
        raise EnterpriseServiceError(502, 'llm_call_failed', f'模型调用失败：{type(exc).__name__}') from exc
    finally:
        if hook_attached and callable(getattr(client, 'set_usage_hook', None)):
            try:
                client.set_usage_hook(None)
            except Exception:
                pass

    if not hook_attached:
        record_usage_fallback(
            session,
            llm_resp,
            tenant_id=int(tenant_id),
            user_id=(actor or {}).get('uid'),
            module='interpretation',
            target_id=policy.policy_id,
            model_name=model_name,
            call_type='chat',
        )

    raw_content = getattr(llm_resp, 'content', None)
    if raw_content is None:
        if isinstance(llm_resp, dict):
            raw_content = llm_resp.get('content', '')
        elif isinstance(llm_resp, str):
            raw_content = llm_resp
        else:
            raw_content = ''

    try:
        draft_obj = _extract_json_object(str(raw_content))
    except Exception as exc:
        raise EnterpriseServiceError(502, 'llm_invalid_output', '模型返回内容无法解析为合法五段 JSON') from exc

    # 强制使用服务端 policy_id / profile_id，忽略模型可能伪造的 ID
    payload: dict[str, Any] = {
        'policy_id': policy.policy_id,
        'profile_id': int(prof.id),
        'sections': draft_obj.get('sections'),
    }

    gate = validate_citations(
        session,
        int(tenant_id),
        payload,
        enqueue_review=True,
        enterprise_id=ent.id,
    )

    now = datetime.now()
    version = _policy_version_for(session, policy)

    # 旧的 current 记录退位
    old_rows = (
        session.query(PolicyInterpretation)
        .filter(
            PolicyInterpretation.tenant_id == int(tenant_id),
            PolicyInterpretation.enterprise_id == ent.id,
            PolicyInterpretation.policy_id == policy.policy_id,
            PolicyInterpretation.is_current.is_(True),
        )
        .all()
    )
    for old in old_rows:
        old.is_current = False
        if old.status == 'published':
            old.status = 'superseded'
        old.updated_at = now

    is_pub = bool(gate['publishable'])
    interp = PolicyInterpretation(
        tenant_id=int(tenant_id),
        enterprise_id=ent.id,
        policy_id=policy.policy_id,
        policy_version=version,
        status='published' if is_pub else 'pending_review',
        is_current=True,
        sections=payload['sections'] if isinstance(payload.get('sections'), list) else [],
        citations=gate['citations'],
        facts=gate['facts'],
        errors=gate['errors'],
        review_code=gate['review_code'],
        model_env=model_env,
        model_name=model_name,
        created_by=str((actor or {}).get('sub') or 'system'),
        created_at=now,
        published_at=now if is_pub else None,
        updated_at=now,
    )
    session.add(interp)
    session.flush()

    if gate['review_code']:
        rev_row = (
            session.query(PolicyReviewTask)
            .filter(PolicyReviewTask.review_code == gate['review_code'])
            .first()
        )
        if rev_row is not None:
            rev_row.interpretation_id = interp.id

    if is_pub:
        # 新版本无硬错误自动发布时，同步收口同租户同政策旧的 pending / needs_revision 复核单（只追加历史，绝不删单）
        stale_tasks = (
            session.query(PolicyReviewTask)
            .filter(
                PolicyReviewTask.tenant_id == int(tenant_id),
                PolicyReviewTask.policy_id == policy.policy_id,
                PolicyReviewTask.review_type == REVIEW_TYPE_CITATION_FAILED,
                PolicyReviewTask.status.in_(('pending', 'needs_revision')),
            )
            .all()
        )
        resolver_name = str((actor or {}).get('sub') or 'system')
        resolver_role = str((actor or {}).get('role') or 'system')
        for stale in stale_tasks:
            prev_status = (stale.status or 'pending').strip()
            existing_hist = list(stale.history) if isinstance(stale.history, list) else []
            stale.status = 'approved'
            stale.resolved_at = now
            stale.resolved_by = resolver_name
            stale.updated_at = now
            stale.history = [
                *existing_hist,
                {
                    'at': now.isoformat(),
                    'actor': resolver_name,
                    'role': resolver_role,
                    'action': 'auto_resolved_by_regenerate',
                    'from_status': prev_status,
                    'to_status': 'approved',
                    'note': '重新生成解读已通过引用核验并自动发布，系统同步收口旧待审单',
                    'error_count': len(gate['errors']),
                },
            ]

    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'system'),
        role=str((actor or {}).get('role') or 'user'),
        tenant_id=int(tenant_id),
        action='interpretation_published' if is_pub else 'interpretation_pending_review',
        target=policy.policy_id,
        detail=json.dumps({
            'enterprise_id': ent.id,
            'publishable': is_pub,
            'error_count': len(gate['errors']),
            'review_code': gate['review_code'],
        }, ensure_ascii=False),
        created_at=now,
    ))
    session.flush()

    actor_name = str((actor or {}).get('sub') or '').strip()
    if actor_name:
        notify_by_username_safe(
            session,
            tenant_id=int(tenant_id),
            username=actor_name,
            category='task_progress',
            title='政策解读已生成并发布' if is_pub else '政策解读已转入人工复核',
            content=(
                f'政策《{policy.title}》的五段式解读已通过引用核验并发布，可前往详情页查阅。'
                if is_pub
                else f'政策《{policy.title}》的自动解读未通过引用核验，已转入人工复核队列，完成后将通知您。'
            ),
            related_type='policy',
            related_id=policy.policy_id,
            link_path=f'/policies/{policy.policy_id}',
        )
    if not is_pub:
        # 隐私红线：入队通知严禁传递企业名称或发起方私有信息
        notify_review_enqueued_safe(
            session,
            source_tenant_id=int(tenant_id),
            policy_title=policy.title,
            review_code=gate['review_code'],
        )

    resp = _base_interp_response(policy, version, int(round((time.perf_counter() - t0) * 1000)))
    resp['status'] = 'published' if is_pub else 'pending_review'
    resp['review_code'] = gate['review_code']
    resp['facts'] = gate['facts']
    resp['errors'] = gate['errors']
    resp['published_at'] = interp.published_at.isoformat() if interp.published_at else None
    resp['updated_at'] = interp.updated_at.isoformat() if interp.updated_at else None
    if is_pub:
        resp['sections'] = list(interp.sections or [])
        resp['citations'] = list(gate['citations'])
    return resp
