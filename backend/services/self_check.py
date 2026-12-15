# -*- coding: utf-8 -*-
"""C6 · 适用条件自评清单服务（E1，100% 确定性 0-Token）。

铁律：
1. 仅基于全局 policy_conditions 生成清单，严禁用大模型编造条件；
2. 仅汇总「否（no）」与「不确定（uncertain）」及原文条款出处，严禁打分/排名/资格结论；
3. 每次提交/修改/撤回在 policy_self_checks 只追加新行（递增 version_no），保留完整历史；
4. 严格按 (tenant_id, enterprise_id, policy_id) 隔离，跨租户一律 404。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy.orm import Session

from backend.models import (
    Policy,
    PolicyClause,
    PolicyCondition,
    PolicySelfCheck,
)
from backend.services.enterprise import EnterpriseServiceError
from backend.services.interpretation import _resolve_target_profile
from backend.services.policy_guard import LINK_ONLY_LABEL

SELF_CHECK_DISCLAIMER = '本自评清单仅用于对照政策原文逐条核对自身条件，不构成申报资格认定，不承诺申报通过，不替代官方审核。'
EMPTY_CONDITIONS_MSG = '该政策暂无结构化适用条件清单，可参考五段解读或原文条款自行核对'
ALLOWED_ANSWERS = frozenset({'yes', 'no', 'uncertain'})


def _match_clause(cond: PolicyCondition, clauses: list[PolicyClause]) -> Optional[PolicyClause]:
    """确定性匹配条件所属原文条款（优先 char_start/end 覆盖，其次 quote 包含）。"""
    if cond.char_start is not None and cond.char_end is not None:
        for cl in clauses:
            if cl.char_start <= cond.char_start < cond.char_end <= cl.char_end:
                return cl
    q = (cond.quote or '').strip()
    if q:
        for cl in clauses:
            if q in (cl.text or ''):
                return cl
    return None


def _build_condition_items(
    policy: Policy,
    conditions: list[PolicyCondition],
    clauses: list[PolicyClause],
    answers: dict[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    items: list[dict[str, Any]] = []
    no_items: list[dict[str, Any]] = []
    uncertain_items: list[dict[str, Any]] = []

    for cond in conditions:
        cl = _match_clause(cond, clauses)
        ans = answers.get(cond.gold_id)
        if ans not in ALLOWED_ANSWERS:
            ans = None
        clause_seq = int(cl.seq) if cl is not None else None
        clause_no = (cl.clause_no or f'原文段 {cl.seq}') if cl is not None else None
        item = {
            'gold_id': cond.gold_id,
            'condition_kind': cond.condition_kind,
            'subject': cond.subject,
            'article_locator': cond.article_locator,
            'authority_title': cond.authority_title,
            'quote': cond.quote,
            'char_start': cond.char_start,
            'char_end': cond.char_end,
            'clause_seq': clause_seq,
            'clause_no': clause_no,
            'threshold_raw': cond.threshold_raw,
            'threshold_unit': cond.threshold_unit,
            'label_note': cond.label_note,
            'source_url': policy.source_url,
            'answer': ans,
        }
        items.append(item)
        if ans in ('no', 'uncertain'):
            summary_row = {
                'gold_id': cond.gold_id,
                'status': ans,
                'article_locator': cond.article_locator,
                'quote': cond.quote,
                'char_start': cond.char_start,
                'char_end': cond.char_end,
                'clause_seq': clause_seq,
                'clause_no': clause_no,
                'threshold_raw': cond.threshold_raw,
                'threshold_unit': cond.threshold_unit,
                'source_url': policy.source_url,
            }
            if ans == 'no':
                no_items.append(summary_row)
            else:
                uncertain_items.append(summary_row)

    return items, no_items, uncertain_items


def _serialize_versions(rows: list[PolicySelfCheck]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        missing_list = row.missing if isinstance(row.missing, list) else []
        uncertain_list = row.uncertain_items if isinstance(row.uncertain_items, list) else []
        out.append({
            'id': int(row.id),
            'version_no': int(row.version_no or 1),
            'no_count': len(missing_list),
            'uncertain_count': len(uncertain_list),
            'note': row.note,
            'created_by': row.created_by,
            'created_at': row.created_at.isoformat() if row.created_at else None,
        })
    return out


def get_self_check(
    session: Session,
    tenant_id: int,
    policy_id: str,
    *,
    profile_id: Optional[int] = None,
) -> dict[str, Any]:
    """读取单条政策适用条件清单、最新三态勾选、缺项汇总及历史版本。"""
    policy = session.get(Policy, policy_id)
    if policy is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '政策不存在')

    ent, _prof = _resolve_target_profile(session, tenant_id, profile_id, require_confirmed=True)

    conditions = (
        session.query(PolicyCondition)
        .filter(PolicyCondition.policy_id == policy.policy_id)
        .order_by(PolicyCondition.gold_id.asc())
        .all()
    )
    clauses = (
        session.query(PolicyClause)
        .filter(PolicyClause.policy_id == policy.policy_id)
        .order_by(PolicyClause.seq.asc())
        .all()
    )
    history_rows = (
        session.query(PolicySelfCheck)
        .filter(
            PolicySelfCheck.tenant_id == int(tenant_id),
            PolicySelfCheck.enterprise_id == ent.id,
            PolicySelfCheck.policy_id == policy.policy_id,
        )
        .order_by(PolicySelfCheck.id.desc())
        .all()
    )
    latest = history_rows[0] if history_rows else None
    latest_answers = dict(latest.answers) if (latest is not None and isinstance(latest.answers, dict)) else {}

    policy_status = (policy.status or 'active').strip() or 'active'
    is_link_only = policy.content_status == 'link_only'
    body_label = policy.body_status_label or (LINK_ONLY_LABEL if is_link_only else None)

    if not conditions:
        return {
            'policy_id': policy.policy_id,
            'policy_title': policy.title,
            'policy_status': policy_status,
            'content_status': policy.content_status,
            'body_status_label': body_label,
            'has_conditions': False,
            'empty_message': (f'正文待补充（仅外链）· {EMPTY_CONDITIONS_MSG}' if is_link_only else EMPTY_CONDITIONS_MSG),
            'items': [],
            'answers': {},
            'no_items': [],
            'uncertain_items': [],
            'version_no': int(latest.version_no) if latest is not None else None,
            'history_count': len(history_rows),
            'versions': _serialize_versions(history_rows),
            'disclaimer': SELF_CHECK_DISCLAIMER,
        }

    items, no_items, uncertain_items = _build_condition_items(policy, conditions, clauses, latest_answers)
    return {
        'policy_id': policy.policy_id,
        'policy_title': policy.title,
        'policy_status': policy_status,
        'content_status': policy.content_status,
        'body_status_label': body_label,
        'has_conditions': True,
        'empty_message': None,
        'items': items,
        'answers': latest_answers,
        'no_items': no_items,
        'uncertain_items': uncertain_items,
        'version_no': int(latest.version_no) if latest is not None else None,
        'history_count': len(history_rows),
        'versions': _serialize_versions(history_rows),
        'disclaimer': SELF_CHECK_DISCLAIMER,
    }


def submit_self_check(
    session: Session,
    tenant_id: int,
    policy_id: str,
    answers: dict[str, str],
    *,
    profile_id: Optional[int] = None,
    note: Optional[str] = None,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """提交/修改/撤回自评勾选：只追加保留历史版本，只汇总「否/不确定」。"""
    policy = session.get(Policy, policy_id)
    if policy is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '政策不存在')

    ent, _prof = _resolve_target_profile(session, tenant_id, profile_id, require_confirmed=True)

    conditions = (
        session.query(PolicyCondition)
        .filter(PolicyCondition.policy_id == policy.policy_id)
        .order_by(PolicyCondition.gold_id.asc())
        .all()
    )
    if not conditions:
        raise EnterpriseServiceError(409, 'no_conditions_available', EMPTY_CONDITIONS_MSG)

    valid_ids = {c.gold_id for c in conditions}
    clean_answers: dict[str, str] = {}
    for gid, val in (answers or {}).items():
        if gid not in valid_ids:
            raise EnterpriseServiceError(422, 'invalid_condition_id', f'存在不属于本政策的条件标识：{gid}')
        if val not in ALLOWED_ANSWERS:
            raise EnterpriseServiceError(422, 'invalid_self_check_answer', '自评勾选值仅允许 yes / no / uncertain')
        clean_answers[str(gid)] = str(val)

    clauses = (
        session.query(PolicyClause)
        .filter(PolicyClause.policy_id == policy.policy_id)
        .order_by(PolicyClause.seq.asc())
        .all()
    )
    items, no_items, uncertain_items = _build_condition_items(policy, conditions, clauses, clean_answers)

    prev = (
        session.query(PolicySelfCheck)
        .filter(
            PolicySelfCheck.tenant_id == int(tenant_id),
            PolicySelfCheck.enterprise_id == ent.id,
            PolicySelfCheck.policy_id == policy.policy_id,
        )
        .order_by(PolicySelfCheck.id.desc())
        .first()
    )
    next_version = (int(prev.version_no or 1) + 1) if prev is not None else 1

    # 只追加新行，绝不覆盖旧版本
    row = PolicySelfCheck(
        tenant_id=int(tenant_id),
        enterprise_id=ent.id,
        policy_id=policy.policy_id,
        version_no=next_version,
        answers=clean_answers,
        missing=no_items,
        uncertain_items=uncertain_items,
        note=(note or '').strip() or None,
        created_by=str((actor or {}).get('sub') or 'user'),
        created_at=datetime.now(),
    )
    session.add(row)
    session.flush()

    history_rows = (
        session.query(PolicySelfCheck)
        .filter(
            PolicySelfCheck.tenant_id == int(tenant_id),
            PolicySelfCheck.enterprise_id == ent.id,
            PolicySelfCheck.policy_id == policy.policy_id,
        )
        .order_by(PolicySelfCheck.id.desc())
        .all()
    )
    policy_status = (policy.status or 'active').strip() or 'active'
    return {
        'policy_id': policy.policy_id,
        'policy_title': policy.title,
        'policy_status': policy_status,
        'content_status': policy.content_status,
        'body_status_label': policy.body_status_label,
        'has_conditions': True,
        'empty_message': None,
        'items': items,
        'answers': clean_answers,
        'no_items': no_items,
        'uncertain_items': uncertain_items,
        'version_no': next_version,
        'history_count': len(history_rows),
        'versions': _serialize_versions(history_rows),
        'disclaimer': SELF_CHECK_DISCLAIMER,
    }
