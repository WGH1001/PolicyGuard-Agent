# -*- coding: utf-8 -*-
"""C5 · 政策解读人工复核队列服务（状态机、防绕过护栏、revise 重走闸门、只追加历史）。"""
from __future__ import annotations

from datetime import datetime
import json
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import (
    AuditLog,
    Policy,
    PolicyClause,
    PolicyInterpretation,
    PolicyReviewTask,
)
from backend.services.enterprise import EnterpriseServiceError
from backend.services.notifications import notify_review_resolved_safe
from core.citation_gate import has_hard_errors, validate_citations

VALID_TRANSITIONS: dict[str, frozenset[str]] = {
    'pending': frozenset({'approve', 'reject', 'request_revision', 'revise'}),
    'needs_revision': frozenset({'approve', 'reject', 'revise'}),
    'approved': frozenset(),
    'rejected': frozenset(),
}

TERMINAL_STATUSES: frozenset[str] = frozenset({'approved', 'rejected'})


class ReviewGateFailedError(EnterpriseServiceError):
    """revise 重检未通过（已持久化更新后返回 422）。"""

    def __init__(self, message: str, *, errors: list[dict[str, Any]], facts: list[dict[str, Any]]) -> None:
        super().__init__(422, 'citation_gate_failed', message)
        self.errors = errors
        self.facts = facts


def _parse_json_list(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []
    return []


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _find_task(session: Session, review_id_or_code: str, *, for_update: bool = False) -> PolicyReviewTask:
    raw = str(review_id_or_code or '').strip()
    if not raw:
        raise EnterpriseServiceError(404, 'review_not_found', '复核记录不存在')
    if raw.isdigit():
        stmt = select(PolicyReviewTask).where(PolicyReviewTask.id == int(raw))
    else:
        stmt = select(PolicyReviewTask).where(PolicyReviewTask.review_code == raw)
    if for_update:
        dialect_name = getattr(getattr(session, 'bind', None), 'dialect', None)
        if dialect_name is not None and dialect_name.name == 'postgresql':
            stmt = stmt.with_for_update()
    task = session.scalar(stmt)
    if task is None:
        raise EnterpriseServiceError(404, 'review_not_found', '复核记录不存在')
    return task


def _serialize_summary(task: PolicyReviewTask, policy: Optional[Policy]) -> dict[str, Any]:
    errors = _parse_json_list(task.reason)
    return {
        'id': int(task.id),
        'review_code': task.review_code or f'REV-{task.id}',
        'policy_id': task.policy_id,
        'policy_title': policy.title if policy is not None else None,
        'policy_status': (policy.status or 'active') if policy is not None else None,
        'review_type': task.review_type or 'citation_validation_failed',
        'risk_level': task.risk_level or 'high',
        'status': task.status or 'pending',
        'error_count': len(errors),
        'has_hard_errors': has_hard_errors(errors),
        'assignee': task.assignee,
        'note': task.note,
        'created_at': task.created_at.isoformat() if task.created_at else None,
        'updated_at': task.updated_at.isoformat() if task.updated_at else None,
        'resolved_at': task.resolved_at.isoformat() if task.resolved_at else None,
        'resolved_by': task.resolved_by,
    }


def _serialize_detail(session: Session, task: PolicyReviewTask) -> dict[str, Any]:
    policy = session.get(Policy, task.policy_id)
    base = _serialize_summary(task, policy)
    errors = _parse_json_list(task.reason)
    summary = _parse_json_dict(task.summary)
    history = _parse_json_list(task.history)
    facts: list[dict[str, Any]] = []
    if task.interpretation_id is not None:
        interp = session.get(PolicyInterpretation, task.interpretation_id)
        if interp is not None and isinstance(interp.facts, list):
            facts = list(interp.facts)
    clause_rows = (
        session.query(PolicyClause)
        .filter(PolicyClause.policy_id == task.policy_id)
        .order_by(PolicyClause.seq.asc())
        .all()
    )
    clauses = [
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
    ]
    base.update({
        'errors': errors,
        'facts': facts,
        'summary': summary,
        'history': history,
        'clauses': clauses,
    })
    return base


def list_reviews(
    session: Session,
    *,
    status: Optional[str] = None,
    review_type: Optional[str] = None,
    policy_id: Optional[str] = None,
) -> dict[str, Any]:
    query = session.query(PolicyReviewTask)
    if status and status.strip():
        query = query.filter(PolicyReviewTask.status == status.strip())
    if review_type and review_type.strip():
        query = query.filter(PolicyReviewTask.review_type == review_type.strip())
    if policy_id and policy_id.strip():
        query = query.filter(PolicyReviewTask.policy_id == policy_id.strip())
    tasks = query.order_by(PolicyReviewTask.id.desc()).all()

    pids = list({t.policy_id for t in tasks})
    policy_map: dict[str, Policy] = {}
    if pids:
        policy_map = {
            p.policy_id: p
            for p in session.query(Policy).filter(Policy.policy_id.in_(pids)).all()
        }
    pending_count = (
        session.query(PolicyReviewTask)
        .filter(PolicyReviewTask.status == 'pending')
        .count()
    )
    return {
        'items': [_serialize_summary(t, policy_map.get(t.policy_id)) for t in tasks],
        'total': len(tasks),
        'pending_count': int(pending_count),
    }


def get_review_detail(session: Session, review_id_or_code: str) -> dict[str, Any]:
    task = _find_task(session, review_id_or_code)
    return _serialize_detail(session, task)


def _append_history(
    task: PolicyReviewTask,
    *,
    actor_name: str,
    actor_role: str,
    action: str,
    from_status: str,
    to_status: str,
    note: Optional[str],
    errors_count: Optional[int] = None,
) -> None:
    existing = _parse_json_list(task.history)
    entry: dict[str, Any] = {
        'at': datetime.now().isoformat(),
        'actor': actor_name,
        'role': actor_role,
        'action': action,
        'from_status': from_status,
        'to_status': to_status,
        'note': (note or '').strip() or None,
    }
    if errors_count is not None:
        entry['error_count'] = int(errors_count)
    # 只追加，不覆盖历史记录
    task.history = [*existing, entry]


def _write_audit(
    session: Session,
    actor: dict[str, Any],
    action: str,
    target: str,
    detail: dict[str, Any],
) -> None:
    session.add(AuditLog(
        user_name=str(actor.get('sub') or 'reviewer'),
        role=str(actor.get('role') or 'reviewer'),
        tenant_id=actor.get('tenant_id'),
        action=action,
        target=target,
        detail=json.dumps(detail, ensure_ascii=False),
        created_at=datetime.now(),
    ))


def _publish_linked_interpretation(
    session: Session,
    task: PolicyReviewTask,
    *,
    sections: Optional[list[dict[str, Any]]] = None,
    citations: Optional[list[dict[str, Any]]] = None,
    facts: Optional[list[dict[str, Any]]] = None,
    errors: Optional[list[dict[str, Any]]] = None,
) -> None:
    if task.interpretation_id is None:
        return
    interp = session.get(PolicyInterpretation, task.interpretation_id)
    if interp is None:
        return
    now = datetime.now()
    # 旧的已发布版本标记 superseded
    (
        session.query(PolicyInterpretation)
        .filter(
            PolicyInterpretation.tenant_id == interp.tenant_id,
            PolicyInterpretation.enterprise_id == interp.enterprise_id,
            PolicyInterpretation.policy_id == interp.policy_id,
            PolicyInterpretation.id != interp.id,
            PolicyInterpretation.is_current.is_(True),
        )
        .update({'is_current': False, 'status': 'superseded', 'updated_at': now}, synchronize_session=False)
    )
    if sections is not None:
        interp.sections = sections
    if citations is not None:
        interp.citations = citations
    if facts is not None:
        interp.facts = facts
    if errors is not None:
        interp.errors = errors
    interp.status = 'published'
    interp.is_current = True
    interp.published_at = now
    interp.updated_at = now


def _emit_resolved_notification(session: Session, task: PolicyReviewTask, action: str) -> None:
    policy = session.get(Policy, task.policy_id)
    interp = session.get(PolicyInterpretation, task.interpretation_id) if task.interpretation_id is not None else None
    target_tid = interp.tenant_id if interp is not None else task.tenant_id
    if target_tid is None:
        return
    notify_review_resolved_safe(
        session,
        target_tenant_id=int(target_tid),
        creator_username=(interp.created_by if interp is not None else None),
        policy_title=(policy.title if policy is not None else '相关政策'),
        action=action,
        review_code=task.review_code,
        policy_id=task.policy_id,
    )


def decide_review(
    session: Session,
    review_id_or_code: str,
    action: str,
    *,
    actor: dict[str, Any],
    note: Optional[str] = None,
    revised_payload: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """执行复核状态机动作，严防硬错误绕过 approve；revise 强制重走 citation_gate。"""
    task = _find_task(session, review_id_or_code, for_update=True)
    current_status = (task.status or 'pending').strip()
    allowed = VALID_TRANSITIONS.get(current_status, frozenset())
    if action not in allowed:
        raise EnterpriseServiceError(
            409,
            'invalid_review_transition',
            f'当前状态（{current_status}）不允许执行动作「{action}」',
        )

    actor_name = str(actor.get('sub') or 'reviewer')
    actor_role = str(actor.get('role') or 'reviewer')
    now = datetime.now()
    existing_errors = _parse_json_list(task.reason)

    if action == 'approve':
        # 硬错误防绕过护栏：仅空错或仅剩 fact_semantics_uncertain 才允许直接通过
        if has_hard_errors(existing_errors):
            raise EnterpriseServiceError(
                409,
                'review_hard_error_blocks_approve',
                '仍存在引用硬错误，禁止直接通过，请先使用「改写并重检」修正后再发布',
            )
        task.status = 'approved'
        task.assignee = task.assignee or actor_name
        task.note = note if note is not None else task.note
        task.resolved_at = now
        task.resolved_by = actor_name
        task.updated_at = now
        _publish_linked_interpretation(session, task)
        _append_history(
            task,
            actor_name=actor_name,
            actor_role=actor_role,
            action='approve',
            from_status=current_status,
            to_status='approved',
            note=note,
            errors_count=len(existing_errors),
        )
        _write_audit(
            session, actor, 'review_approved', task.review_code or str(task.id),
            {'policy_id': task.policy_id, 'from': current_status, 'note': note},
        )
        session.flush()
        _emit_resolved_notification(session, task, 'approve')
        return {
            'ok': True,
            'review': _serialize_detail(session, task),
            'publishable': True,
            'errors': existing_errors,
            'facts': _serialize_detail(session, task)['facts'],
        }

    if action == 'reject':
        task.status = 'rejected'
        task.assignee = task.assignee or actor_name
        task.note = note if note is not None else task.note
        task.resolved_at = now
        task.resolved_by = actor_name
        task.updated_at = now
        if task.interpretation_id is not None:
            interp = session.get(PolicyInterpretation, task.interpretation_id)
            if interp is not None:
                interp.status = 'rejected'
                interp.is_current = False
                interp.updated_at = now
        _append_history(
            task,
            actor_name=actor_name,
            actor_role=actor_role,
            action='reject',
            from_status=current_status,
            to_status='rejected',
            note=note,
        )
        _write_audit(
            session, actor, 'review_rejected', task.review_code or str(task.id),
            {'policy_id': task.policy_id, 'from': current_status, 'note': note},
        )
        session.flush()
        _emit_resolved_notification(session, task, 'reject')
        return {
            'ok': True,
            'review': _serialize_detail(session, task),
            'publishable': False,
            'errors': existing_errors,
            'facts': [],
        }

    if action == 'request_revision':
        task.status = 'needs_revision'
        task.assignee = task.assignee or actor_name
        task.note = note if note is not None else task.note
        task.updated_at = now
        _append_history(
            task,
            actor_name=actor_name,
            actor_role=actor_role,
            action='request_revision',
            from_status=current_status,
            to_status='needs_revision',
            note=note,
        )
        _write_audit(
            session, actor, 'review_request_revision', task.review_code or str(task.id),
            {'policy_id': task.policy_id, 'from': current_status, 'note': note},
        )
        session.flush()
        _emit_resolved_notification(session, task, 'request_revision')
        return {
            'ok': True,
            'review': _serialize_detail(session, task),
            'publishable': False,
            'errors': existing_errors,
            'facts': [],
        }

    # action == 'revise'：强制重走 core/citation_gate.validate_citations()
    if not isinstance(revised_payload, dict):
        raise EnterpriseServiceError(422, 'invalid_payload', '改写内容必须为合法对象')
    stored_summary = _parse_json_dict(task.summary)
    eff_payload = dict(revised_payload)
    # 锁定原政策与原画像，防止改写时偷换政策
    eff_payload['policy_id'] = task.policy_id
    if 'profile_id' not in eff_payload and stored_summary.get('profile_id') is not None:
        eff_payload['profile_id'] = stored_summary['profile_id']

    eff_tenant_id = task.tenant_id if task.tenant_id is not None else actor.get('tenant_id')
    if eff_tenant_id is None:
        raise EnterpriseServiceError(422, 'tenant_missing', '复核记录缺少所属租户上下文')

    gate_result = validate_citations(
        session,
        int(eff_tenant_id),
        eff_payload,
        enqueue_review=False,
        enterprise_id=task.enterprise_id,
    )
    new_errors = gate_result['errors']
    new_facts = gate_result['facts']
    new_citations = gate_result['citations']
    new_sections = eff_payload.get('sections') if isinstance(eff_payload.get('sections'), list) else []

    task.reason = json.dumps(new_errors, ensure_ascii=False)
    task.summary = eff_payload
    task.assignee = task.assignee or actor_name
    task.note = note if note is not None else task.note
    task.updated_at = now

    if gate_result['publishable']:
        task.status = 'approved'
        task.resolved_at = now
        task.resolved_by = actor_name
        _publish_linked_interpretation(
            session,
            task,
            sections=new_sections,
            citations=new_citations,
            facts=new_facts,
            errors=new_errors,
        )
        _append_history(
            task,
            actor_name=actor_name,
            actor_role=actor_role,
            action='revise',
            from_status=current_status,
            to_status='approved',
            note=note,
            errors_count=len(new_errors),
        )
        _write_audit(
            session, actor, 'review_revised_approved', task.review_code or str(task.id),
            {'policy_id': task.policy_id, 'from': current_status, 'publishable': True},
        )
        session.flush()
        _emit_resolved_notification(session, task, 'approve')
        return {
            'ok': True,
            'review': _serialize_detail(session, task),
            'publishable': True,
            'errors': new_errors,
            'facts': new_facts,
        }

    # 重检仍失败：保持队列待处理态，持久化最新错误清单并返回 422 citation_gate_failed
    task.status = 'pending' if current_status == 'pending' else 'needs_revision'
    if task.interpretation_id is not None:
        interp = session.get(PolicyInterpretation, task.interpretation_id)
        if interp is not None:
            interp.sections = new_sections
            interp.citations = new_citations
            interp.facts = new_facts
            interp.errors = new_errors
            interp.status = 'pending_review'
            interp.updated_at = now
    _append_history(
        task,
        actor_name=actor_name,
        actor_role=actor_role,
        action='revise',
        from_status=current_status,
        to_status=task.status,
        note=note,
        errors_count=len(new_errors),
    )
    _write_audit(
        session, actor, 'review_revised_failed', task.review_code or str(task.id),
        {'policy_id': task.policy_id, 'from': current_status, 'error_count': len(new_errors)},
    )
    session.flush()
    raise ReviewGateFailedError(
        '改写内容未通过引用闸门校验，已更新错误清单并留在复核队列',
        errors=new_errors,
        facts=new_facts,
    )
