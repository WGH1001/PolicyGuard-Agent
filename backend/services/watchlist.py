# -*- coding: utf-8 -*-
"""C7 · 关注台账服务（F8/F9，严格五态状态机 + 只追加历史 + 变更追踪 + 单条日历联动）。

铁律：
1. 五态严格单向流转：evaluating -> preparing -> submitted -> completed；
   evaluating 仅在政策非 active 时可直转 expired，preparing/submitted 可转 expired；
   completed / expired 为终态，无出边；非法跳转一律 409 invalid_watchlist_transition；
2. 非 active 政策认领直接落为 expired 初始态并标红警示；
3. 禁止删除 completed 已办结记录（409 watchlist_completed_immutable）；
4. 取消关注清理未办结自动派生待办，并将删除前完整快照写入 audit_logs；
5. 变更追踪只提醒已认领且确有状态/版本变化的政策（无变化不打扰）。
"""
from __future__ import annotations

from datetime import date, datetime
import json
from typing import Any, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from backend.models import (
    AuditLog,
    CalendarObligation,
    Enterprise,
    Policy,
    WatchlistItem,
)
from backend.services.calendar import sync_watchlist_item_obligations
from backend.services.enterprise import EnterpriseServiceError
from backend.services.interpretation import _policy_version_for, _resolve_target_profile
from backend.services.notifications import notify_watchlist_inactive_safe

WATCHLIST_STATUSES = ('evaluating', 'preparing', 'submitted', 'completed', 'expired')
WATCHLIST_TERMINAL = frozenset({'completed', 'expired'})
WATCHLIST_STATUS_LABELS: dict[str, str] = {
    'evaluating': '待评估',
    'preparing': '准备中',
    'submitted': '已申报',
    'completed': '已办结',
    'expired': '已失效',
}
_BASE_TRANSITIONS: dict[str, tuple[str, ...]] = {
    'evaluating': ('preparing',),
    'preparing': ('submitted', 'expired'),
    'submitted': ('completed', 'expired'),
    'completed': (),
    'expired': (),
}


def _norm_status(raw: Optional[str]) -> str:
    st = (raw or 'evaluating').strip() or 'evaluating'
    return 'evaluating' if st == 'watching' else st


def _policy_status(pol: Policy) -> str:
    return (pol.status or 'active').strip() or 'active'


def allowed_next_statuses(current_status: str, policy_status: str) -> list[str]:
    cur = _norm_status(current_status)
    if cur in WATCHLIST_TERMINAL:
        return []
    nxt = list(_BASE_TRANSITIONS.get(cur, ()))
    if cur == 'evaluating' and policy_status != 'active' and 'expired' not in nxt:
        nxt.append('expired')
    return nxt


def _detect_changes_batch(session: Session, policies: list[Policy]) -> dict[str, dict[str, Any]]:
    """批量检测政策变更信号（无 N+1）：非 active / 存在前版 / 被新版修订替代。"""
    if not policies:
        return {}
    pids = [p.policy_id for p in policies]
    forward_ids = list({
        ref.strip()
        for p in policies
        for ref in (p.revision_of, p.supersedes)
        if isinstance(ref, str) and ref.strip() and ref.strip() != p.policy_id
    })

    forward_map: dict[str, Policy] = {}
    if forward_ids:
        for row in session.query(Policy).filter(Policy.policy_id.in_(forward_ids)).all():
            forward_map[row.policy_id] = row

    reverse_map: dict[str, list[Policy]] = {}
    reverse_rows = (
        session.query(Policy)
        .filter(or_(Policy.revision_of.in_(pids), Policy.supersedes.in_(pids)))
        .order_by(Policy.published_at.desc(), Policy.policy_id.asc())
        .all()
    )
    for row in reverse_rows:
        for ref in (row.revision_of, row.supersedes):
            if isinstance(ref, str) and ref.strip() in pids and row.policy_id != ref.strip():
                reverse_map.setdefault(ref.strip(), []).append(row)

    result: dict[str, dict[str, Any]] = {}
    for pol in policies:
        signals: list[dict[str, Any]] = []
        pol_st = _policy_status(pol)
        compare_id: Optional[str] = None

        if pol_st != 'active':
            signals.append({
                'type': 'status_inactive',
                'label': f'政策当前处于非现行状态（[状态:{pol_st}]）',
                'status': pol_st,
                'related_policy_id': None,
            })

        fwd_ref = (pol.supersedes or pol.revision_of or '').strip()
        if fwd_ref and fwd_ref != pol.policy_id:
            fwd_pol = forward_map.get(fwd_ref)
            compare_id = compare_id or (fwd_pol.policy_id if fwd_pol is not None else fwd_ref)
            signals.append({
                'type': 'has_previous_version',
                'label': '已关联历史版本，可对照查看条款差异',
                'status': _policy_status(fwd_pol) if fwd_pol is not None else None,
                'related_policy_id': compare_id,
            })

        newer_list = reverse_map.get(pol.policy_id) or []
        if newer_list:
            newest = newer_list[0]
            compare_id = compare_id or newest.policy_id
            signals.append({
                'type': 'superseded_by_newer',
                'label': '库内已有更新/替代版本，可对照查看条款差异',
                'status': _policy_status(newest),
                'related_policy_id': newest.policy_id,
            })

        result[pol.policy_id] = {
            'has_change': bool(signals),
            'signals': signals,
            'change_summary': '；'.join(s['label'] for s in signals) if signals else None,
            'compare_policy_id': compare_id,
        }
    return result


def _append_history(
    item: WatchlistItem,
    *,
    actor: Optional[dict[str, Any]],
    action: str,
    from_status: Optional[str],
    to_status: Optional[str],
    changes: Optional[dict[str, Any]] = None,
    note: Optional[str] = None,
) -> dict[str, Any]:
    hist = list(item.history or [])
    entry = {
        'seq': len(hist) + 1,
        'timestamp': datetime.now().isoformat(),
        'actor': str((actor or {}).get('sub') or 'user'),
        'role': str((actor or {}).get('role') or 'user'),
        'action': action,
        'from_status': from_status,
        'to_status': to_status,
        'changes': changes or {},
        'note': note,
    }
    hist.append(entry)
    item.history = hist
    return entry


def _serialize_item(
    item: WatchlistItem,
    pol: Policy,
    change_info: dict[str, Any],
    *,
    current_version: Optional[str] = None,
) -> dict[str, Any]:
    st = _norm_status(item.status)
    pol_st = _policy_status(pol)
    policy_inactive = pol_st != 'active'
    is_expired = st == 'expired' or policy_inactive
    acknowledged = bool(
        change_info['has_change']
        and item.acknowledged_version
        and current_version
        and item.acknowledged_version == current_version
    )
    return {
        'id': int(item.id),
        'enterprise_id': int(item.enterprise_id),
        'policy_id': item.policy_id,
        'policy_title': pol.title,
        'policy_status': pol_st,
        'policy_type': pol.policy_type,
        'region_name': pol.region_name,
        'document_no': pol.document_no,
        'source_url': pol.source_url,
        'policy_deadline': pol.deadline.isoformat() if pol.deadline else None,
        'target_deadline': item.target_deadline.isoformat() if item.target_deadline else None,
        'status': st,
        'status_label': WATCHLIST_STATUS_LABELS.get(st, st),
        'allowed_next_statuses': allowed_next_statuses(st, pol_st),
        'is_terminal': st in WATCHLIST_TERMINAL,
        'is_expired': is_expired,
        'policy_inactive': policy_inactive,
        'has_change': bool(change_info['has_change']),
        'change_summary': change_info['change_summary'],
        'compare_policy_id': change_info['compare_policy_id'],
        'acknowledged': acknowledged,
        'owner': item.owner,
        'note': item.note,
        'history_count': len(item.history or []),
        'created_at': item.created_at.isoformat() if item.created_at else None,
        'updated_at': item.updated_at.isoformat() if item.updated_at else None,
    }


def _get_item_for_tenant(session: Session, tenant_id: int, item_id: int) -> tuple[WatchlistItem, Policy]:
    row = (
        session.query(WatchlistItem)
        .join(Enterprise, Enterprise.id == WatchlistItem.enterprise_id)
        .filter(
            WatchlistItem.id == int(item_id),
            WatchlistItem.tenant_id == int(tenant_id),
            Enterprise.tenant_id == int(tenant_id),
            Enterprise.archived_at.is_(None),
        )
        .first()
    )
    if row is None:
        raise EnterpriseServiceError(404, 'watchlist_not_found', '未找到指定的关注台账记录')
    pol = session.get(Policy, row.policy_id)
    if pol is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '关联政策不存在')
    return row, pol


def claim_watchlist_item(
    session: Session,
    tenant_id: int,
    *,
    policy_id: str,
    owner: Optional[str] = None,
    target_deadline: Optional[date] = None,
    note: Optional[str] = None,
    profile_id: Optional[int] = None,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    tid = int(tenant_id)
    ent, _prof = _resolve_target_profile(session, tid, profile_id=profile_id, require_confirmed=True)

    clean_pid = (policy_id or '').strip()
    pol = session.get(Policy, clean_pid) if clean_pid else None
    if pol is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '未找到指定的政策文件')

    dup = (
        session.query(WatchlistItem)
        .filter(
            WatchlistItem.tenant_id == tid,
            WatchlistItem.enterprise_id == ent.id,
            WatchlistItem.policy_id == pol.policy_id,
        )
        .first()
    )
    if dup is not None:
        raise EnterpriseServiceError(409, 'watchlist_already_exists', '该政策已在当前企业的关注台账中')

    pol_st = _policy_status(pol)
    init_status = 'expired' if pol_st != 'active' else 'evaluating'

    item = WatchlistItem(
        tenant_id=tid,
        enterprise_id=ent.id,
        policy_id=pol.policy_id,
        status=init_status,
        owner=(owner.strip() if isinstance(owner, str) and owner.strip() else None),
        target_deadline=target_deadline,
        note=(note.strip() if isinstance(note, str) and note.strip() else None),
        history=[],
        created_at=datetime.now(),
        updated_at=datetime.now(),
    )
    _append_history(
        item,
        actor=actor,
        action='created',
        from_status=None,
        to_status=init_status,
        changes={
            'owner': item.owner,
            'target_deadline': item.target_deadline.isoformat() if item.target_deadline else None,
            'policy_status': pol_st,
        },
        note=item.note,
    )
    session.add(item)
    session.flush()

    # 同事务单条联动幂等同步日历义务
    sync_watchlist_item_obligations(session, item, pol)

    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'user'),
        role=str((actor or {}).get('role') or 'user'),
        tenant_id=tid,
        action='watchlist_claim',
        target=f'watchlist:{item.id}',
        detail=json.dumps({'policy_id': pol.policy_id, 'status': init_status}, ensure_ascii=False),
        created_at=datetime.now(),
    ))
    session.flush()

    if pol_st != 'active':
        notify_watchlist_inactive_safe(
            session,
            tenant_id=tid,
            policy_id=pol.policy_id,
            policy_title=pol.title,
            policy_status=pol_st,
            actor_username=(str((actor or {}).get('sub') or '').strip() or None),
        )

    change_map = _detect_changes_batch(session, [pol])
    return _serialize_item(item, pol, change_map[pol.policy_id])


def list_watchlist_items(
    session: Session,
    tenant_id: int,
    *,
    status: Optional[str] = None,
    keyword: Optional[str] = None,
    profile_id: Optional[int] = None,
) -> dict[str, Any]:
    tid = int(tenant_id)
    ent, _prof = _resolve_target_profile(session, tid, profile_id=profile_id, require_confirmed=True)

    if status and status not in WATCHLIST_STATUSES:
        raise EnterpriseServiceError(422, 'invalid_watchlist_status', '不支持的台账状态筛选')

    rows = (
        session.query(WatchlistItem)
        .filter(WatchlistItem.tenant_id == tid, WatchlistItem.enterprise_id == ent.id)
        .order_by(WatchlistItem.updated_at.desc(), WatchlistItem.id.desc())
        .all()
    )
    pol_ids = list({r.policy_id for r in rows})
    pol_map = {
        p.policy_id: p
        for p in (session.query(Policy).filter(Policy.policy_id.in_(pol_ids)).all() if pol_ids else [])
    }
    change_map = _detect_changes_batch(session, list(pol_map.values()))

    counts = {
        'total': 0,
        'evaluating': 0,
        'preparing': 0,
        'submitted': 0,
        'completed': 0,
        'expired': 0,
        'expired_warning': 0,
        'with_changes': 0,
    }
    all_items: list[dict[str, Any]] = []
    for row in rows:
        pol = pol_map.get(row.policy_id)
        if pol is None:
            continue
        c_info = change_map.get(pol.policy_id) or {'has_change': False, 'change_summary': None, 'compare_policy_id': None}
        cur_ver = _policy_version_for(session, pol) if c_info['has_change'] else None
        dto = _serialize_item(row, pol, c_info, current_version=cur_ver)
        all_items.append(dto)
        counts['total'] += 1
        if dto['status'] in WATCHLIST_STATUSES:
            counts[dto['status']] += 1
        if dto['is_expired']:
            counts['expired_warning'] += 1
        if dto['has_change']:
            counts['with_changes'] += 1

    filtered = all_items
    if status:
        filtered = [it for it in filtered if it['status'] == status]
    if keyword and keyword.strip():
        kw = keyword.strip().lower()
        filtered = [
            it for it in filtered
            if kw in (it['policy_title'] or '').lower()
            or kw in (it['document_no'] or '').lower()
            or kw in (it['owner'] or '').lower()
            or kw in (it['note'] or '').lower()
            or kw in (it['region_name'] or '').lower()
        ]

    return {
        'enterprise_id': int(ent.id),
        'enterprise_name': ent.name,
        'counts': counts,
        'items': filtered,
        'total': len(filtered),
    }


def update_watchlist_item(
    session: Session,
    tenant_id: int,
    item_id: int,
    *,
    owner: Optional[str] = None,
    has_owner: bool = False,
    target_deadline: Optional[date] = None,
    has_target_deadline: bool = False,
    note: Optional[str] = None,
    has_note: bool = False,
    status: Optional[str] = None,
    acknowledge_change: bool = False,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    tid = int(tenant_id)
    item, pol = _get_item_for_tenant(session, tid, item_id)
    pol_st = _policy_status(pol)
    cur_status = _norm_status(item.status)

    changes: dict[str, Any] = {}
    new_status = cur_status

    if status is not None:
        target_st = status.strip()
        if target_st not in WATCHLIST_STATUSES:
            raise EnterpriseServiceError(422, 'invalid_watchlist_status', '不支持的台账状态值')
        if target_st != cur_status:
            allowed = allowed_next_statuses(cur_status, pol_st)
            if target_st not in allowed:
                allowed_zh = '、'.join(WATCHLIST_STATUS_LABELS.get(s, s) for s in allowed) if allowed else '无（当前已为终态）'
                raise EnterpriseServiceError(
                    409,
                    'invalid_watchlist_transition',
                    f'不允许从「{WATCHLIST_STATUS_LABELS.get(cur_status, cur_status)}」流转至'
                    f'「{WATCHLIST_STATUS_LABELS.get(target_st, target_st)}」，允许的目标状态：{allowed_zh}',
                )
            changes['status'] = {'from': cur_status, 'to': target_st}
            item.status = target_st
            new_status = target_st

    if has_owner:
        clean_owner = owner.strip() if isinstance(owner, str) and owner.strip() else None
        if item.owner != clean_owner:
            changes['owner'] = {'from': item.owner, 'to': clean_owner}
            item.owner = clean_owner

    deadline_changed = False
    if has_target_deadline and item.target_deadline != target_deadline:
        changes['target_deadline'] = {
            'from': item.target_deadline.isoformat() if item.target_deadline else None,
            'to': target_deadline.isoformat() if target_deadline else None,
        }
        item.target_deadline = target_deadline
        deadline_changed = True

    if has_note:
        clean_note = note.strip() if isinstance(note, str) and note.strip() else None
        if item.note != clean_note:
            changes['note'] = {'from': item.note, 'to': clean_note}
            item.note = clean_note

    cur_ver: Optional[str] = None
    if acknowledge_change:
        cur_ver = _policy_version_for(session, pol)
        if item.acknowledged_version != cur_ver:
            changes['acknowledged_version'] = {'from': item.acknowledged_version, 'to': cur_ver}
            item.acknowledged_version = cur_ver

    if changes:
        action = 'status_transition' if 'status' in changes else 'updated'
        _append_history(
            item,
            actor=actor,
            action=action,
            from_status=cur_status,
            to_status=new_status,
            changes=changes,
            note=item.note if has_note else None,
        )
        item.updated_at = datetime.now()
        session.flush()

        if deadline_changed:
            sync_watchlist_item_obligations(session, item, pol, force_due_refresh=True)

        session.add(AuditLog(
            user_name=str((actor or {}).get('sub') or 'user'),
            role=str((actor or {}).get('role') or 'user'),
            tenant_id=tid,
            action=f'watchlist_{action}',
            target=f'watchlist:{item.id}',
            detail=json.dumps(changes, ensure_ascii=False),
            created_at=datetime.now(),
        ))
        session.flush()

    if pol_st != 'active':
        notify_watchlist_inactive_safe(
            session,
            tenant_id=tid,
            policy_id=pol.policy_id,
            policy_title=pol.title,
            policy_status=pol_st,
            actor_username=(str((actor or {}).get('sub') or '').strip() or None),
        )

    change_map = _detect_changes_batch(session, [pol])
    c_info = change_map[pol.policy_id]
    if c_info['has_change'] and cur_ver is None:
        cur_ver = _policy_version_for(session, pol)
    return _serialize_item(item, pol, c_info, current_version=cur_ver)


def get_watchlist_history(session: Session, tenant_id: int, item_id: int) -> dict[str, Any]:
    item, pol = _get_item_for_tenant(session, int(tenant_id), int(item_id))
    change_map = _detect_changes_batch(session, [pol])
    c_info = change_map[pol.policy_id]
    cur_ver = _policy_version_for(session, pol) if c_info['has_change'] else None
    return {
        'item': _serialize_item(item, pol, c_info, current_version=cur_ver),
        'history': list(item.history or []),
        'signals': c_info['signals'],
    }


def delete_watchlist_item(
    session: Session,
    tenant_id: int,
    item_id: int,
    *,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    tid = int(tenant_id)
    item, pol = _get_item_for_tenant(session, tid, item_id)
    st = _norm_status(item.status)
    if st == 'completed':
        raise EnterpriseServiceError(
            409, 'watchlist_completed_immutable',
            '已办结（终态）的台账记录禁止删除，以保障业务留痕可审计',
        )

    snapshot = {
        'id': int(item.id),
        'enterprise_id': int(item.enterprise_id),
        'policy_id': item.policy_id,
        'policy_title': pol.title,
        'status': st,
        'owner': item.owner,
        'target_deadline': item.target_deadline.isoformat() if item.target_deadline else None,
        'note': item.note,
        'history': list(item.history or []),
    }

    removed_obs = (
        session.query(CalendarObligation)
        .filter(
            CalendarObligation.tenant_id == tid,
            CalendarObligation.enterprise_id == item.enterprise_id,
            CalendarObligation.policy_id == item.policy_id,
            CalendarObligation.status != 'done',
        )
        .all()
    )
    removed_count = len(removed_obs)
    for ob in removed_obs:
        session.delete(ob)

    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'user'),
        role=str((actor or {}).get('role') or 'user'),
        tenant_id=tid,
        action='watchlist_delete',
        target=f'watchlist:{item.id}',
        detail=json.dumps({**snapshot, 'removed_calendar_obligations': removed_count}, ensure_ascii=False),
        created_at=datetime.now(),
    ))
    session.delete(item)
    session.flush()
    return {'ok': True, 'deleted_id': int(item_id), 'removed_calendar_obligations': removed_count}


def list_watchlist_changes(
    session: Session,
    tenant_id: int,
    *,
    profile_id: Optional[int] = None,
) -> dict[str, Any]:
    """只返回已认领且确有状态/版本变化的政策（无变化不打扰）。"""
    tid = int(tenant_id)
    ent, _prof = _resolve_target_profile(session, tid, profile_id=profile_id, require_confirmed=True)

    rows = (
        session.query(WatchlistItem)
        .filter(WatchlistItem.tenant_id == tid, WatchlistItem.enterprise_id == ent.id)
        .order_by(WatchlistItem.updated_at.desc(), WatchlistItem.id.desc())
        .all()
    )
    if not rows:
        return {'enterprise_id': int(ent.id), 'enterprise_name': ent.name, 'items': [], 'total': 0}

    pol_ids = list({r.policy_id for r in rows})
    pol_map = {p.policy_id: p for p in session.query(Policy).filter(Policy.policy_id.in_(pol_ids)).all()}
    change_map = _detect_changes_batch(session, list(pol_map.values()))

    changed_items: list[dict[str, Any]] = []
    for row in rows:
        pol = pol_map.get(row.policy_id)
        if pol is None:
            continue
        c_info = change_map.get(pol.policy_id)
        if not c_info or not c_info['has_change']:
            continue
        cur_ver = _policy_version_for(session, pol)
        base = _serialize_item(row, pol, c_info, current_version=cur_ver)
        base['signals'] = c_info['signals']
        base['policy_version'] = cur_ver
        changed_items.append(base)

    return {
        'enterprise_id': int(ent.id),
        'enterprise_name': ent.name,
        'items': changed_items,
        'total': len(changed_items),
    }
