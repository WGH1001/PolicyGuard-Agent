# -*- coding: utf-8 -*-
"""C7 · 申报日历与分级提醒服务（F10，100% 确定性 0-Token）。

铁律：
1. 明确区分机会型申报窗口（opportunity_window）与强制性合规义务（mandatory_compliance）；
2. T-30 / T-7 / T-3 / T-1 严格按 (due_at - as_of).days 确定性运算，绝不编造假日期；
3. 无窗口合并优先级：due_at = watchlist.target_deadline or policy.deadline，
   幂等维护唯一一条 window_id IS NULL 的日历义务，杜绝部分唯一索引冲突；
4. 同步绝不覆盖用户已标记的 status（done / snoozed）与手动备注。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import re
from typing import Any, Optional

from sqlalchemy.orm import Session

from backend.models import (
    ApplicationWindow,
    AuditLog,
    CalendarObligation,
    Policy,
    WatchlistItem,
)
from backend.services.enterprise import EnterpriseServiceError
from backend.services.interpretation import _resolve_target_profile
from backend.services.notifications import (
    notify_by_username_safe,
    notify_calendar_urgent_safe,
    notify_watchlist_inactive_safe,
)

VALID_OBLIGATION_TYPES = ('opportunity_window', 'mandatory_compliance')
VALID_CALENDAR_STATUSES = ('pending', 'done', 'snoozed')
VALID_REMIND_LEVELS = ('overdue', 'T-1', 'T-3', 'T-7', 'T-30', 'upcoming', 'no_due_date')

_MONTH_RE = re.compile(r'^\d{4}-(0[1-9]|1[0-2])$')
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')

_URGENCY_RANK = {
    'overdue': 0,
    'T-1': 1,
    'T-3': 2,
    'T-7': 3,
    'T-30': 4,
    'upcoming': 5,
    'no_due_date': 6,
}

OBLIGATION_TYPE_LABELS = {
    'opportunity_window': '机会型申报窗口',
    'mandatory_compliance': '强制性合规义务',
}

SUB_TYPE_LABELS = {
    'application_window': '申报批次窗口',
    'custom_deadline': '目标截止日',
    'compliance_rule': '法定合规要求',
    'review': '复核 / 评价节点',
    'annual_report': '年报义务',
    'filing': '备案义务',
    'consultation': '征求意见节点',
}


def parse_iso_date(raw: Optional[str], field_name: str = 'date') -> Optional[date]:
    if raw is None or not str(raw).strip():
        return None
    text = str(raw).strip()
    if not _DATE_RE.fullmatch(text):
        raise EnterpriseServiceError(422, 'invalid_date', f'{field_name} 日期格式不合法，应为 YYYY-MM-DD')
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise EnterpriseServiceError(422, 'invalid_date', f'{field_name} 不是有效公历日期') from exc


def parse_month(raw: Optional[str]) -> Optional[str]:
    if raw is None or not str(raw).strip():
        return None
    text = str(raw).strip()
    if not _MONTH_RE.fullmatch(text):
        raise EnterpriseServiceError(422, 'invalid_date', 'month 格式不合法，应为 YYYY-MM')
    return text


def classify_obligation(policy: Policy, window: Optional[ApplicationWindow] = None) -> tuple[str, str]:
    """确定性区分两类事项：(obligation_type, sub_type)。"""
    if (policy.policy_type or '').strip() == '合规义务':
        return 'mandatory_compliance', 'compliance_rule'

    title = (policy.title or '').strip()
    batch_no = (window.batch_no or '').strip() if window is not None else ''
    combined = f'{title} {batch_no}'

    if '复核' in combined:
        return 'mandatory_compliance', 'review'
    if '年报' in combined:
        return 'mandatory_compliance', 'annual_report'
    if '备案' in combined:
        return 'mandatory_compliance', 'filing'
    if '评价' in combined:
        return 'mandatory_compliance', 'review'
    if '征求意见' in title:
        return 'mandatory_compliance', 'consultation'

    if window is not None:
        return 'opportunity_window', 'application_window'
    return 'opportunity_window', 'custom_deadline'


def compute_remind_level(due_at: Optional[date], as_of: date) -> tuple[Optional[int], str, str]:
    """严格按 (due_at - as_of).days 计算 (days_left, remind_level, remind_label)。"""
    if due_at is None:
        return None, 'no_due_date', '无固定截止日'
    days_left = (due_at - as_of).days
    if days_left < 0:
        return days_left, 'overdue', f'已逾期 {abs(days_left)} 天'
    if days_left == 0:
        return 0, 'T-1', '今日截止'
    if days_left == 1:
        return 1, 'T-1', '距截止 1 天'
    if days_left <= 3:
        return days_left, 'T-3', f'距截止 {days_left} 天'
    if days_left <= 7:
        return days_left, 'T-7', f'距截止 {days_left} 天'
    if days_left <= 30:
        return days_left, 'T-30', f'距截止 {days_left} 天'
    return days_left, 'upcoming', f'{days_left} 天后截止'


def compute_window_phase(
    open_at: Optional[date],
    due_at: Optional[date],
    as_of: date,
) -> Optional[str]:
    if due_at is not None and as_of > due_at:
        return 'closed'
    if open_at is not None and as_of < open_at:
        return 'not_open'
    if open_at is not None or due_at is not None:
        return 'open'
    return None


def _compute_remind_at(due_at: Optional[date]) -> Optional[date]:
    return (due_at - timedelta(days=30)) if due_at is not None else None


def _build_title(policy: Policy, window: Optional[ApplicationWindow], ob_type: str) -> str:
    base = (policy.title or '未命名政策').strip()
    if window is not None and window.batch_no:
        candidate = f'{base} · {window.batch_no}'
    elif ob_type == 'mandatory_compliance':
        candidate = f'{base}（合规追踪）'
    else:
        candidate = base
    return candidate[:256]


def sync_watchlist_item_obligations(
    session: Session,
    item: WatchlistItem,
    policy: Policy,
    *,
    as_of: Optional[date] = None,
    force_due_refresh: bool = False,
) -> dict[str, int]:
    """幂等同步单条关注台账对应的申报日历义务（可在认领/改期同事务调用）。"""
    ref_date = as_of or date.today()
    stats = {'created': 0, 'updated': 0, 'unchanged': 0}

    windows = (
        session.query(ApplicationWindow)
        .filter(ApplicationWindow.policy_id == policy.policy_id)
        .order_by(ApplicationWindow.close_at.asc(), ApplicationWindow.window_id.asc())
        .all()
    )

    def _upsert(
        *,
        window_id: Optional[str],
        ob_type: str,
        sub_type: str,
        title: str,
        open_at: Optional[date],
        due_at: Optional[date],
        default_note: Optional[str] = None,
        allow_clear_due: bool = False,
    ) -> None:
        if window_id is not None:
            existing = (
                session.query(CalendarObligation)
                .filter(
                    CalendarObligation.tenant_id == item.tenant_id,
                    CalendarObligation.enterprise_id == item.enterprise_id,
                    CalendarObligation.policy_id == policy.policy_id,
                    CalendarObligation.window_id == window_id,
                )
                .first()
            )
        else:
            existing = (
                session.query(CalendarObligation)
                .filter(
                    CalendarObligation.tenant_id == item.tenant_id,
                    CalendarObligation.enterprise_id == item.enterprise_id,
                    CalendarObligation.policy_id == policy.policy_id,
                    CalendarObligation.obligation_type == ob_type,
                    CalendarObligation.window_id.is_(None),
                )
                .first()
            )

        effective_due = due_at
        if existing is not None and due_at is None and not allow_clear_due and existing.due_at is not None:
            # 保留用户在日历义务上手动调整过的日期（除非显式清空台账目标截止日）
            effective_due = existing.due_at

        remind_at = _compute_remind_at(effective_due)
        _, remind_level, _ = compute_remind_level(effective_due, ref_date)

        if existing is None:
            row = CalendarObligation(
                tenant_id=item.tenant_id,
                enterprise_id=item.enterprise_id,
                policy_id=policy.policy_id,
                window_id=window_id,
                title=title,
                obligation_type=ob_type,
                sub_type=sub_type,
                open_at=open_at,
                due_at=effective_due,
                remind_at=remind_at,
                remind_level=remind_level,
                status='pending',
                note=default_note,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )
            session.add(row)
            session.flush()
            stats['created'] += 1
            return

        changed = False
        for attr, new_val in (
            ('title', title),
            ('obligation_type', ob_type),
            ('sub_type', sub_type),
            ('open_at', open_at),
            ('due_at', effective_due),
            ('remind_at', remind_at),
            ('remind_level', remind_level),
        ):
            if getattr(existing, attr) != new_val:
                setattr(existing, attr, new_val)
                changed = True
        if changed:
            existing.updated_at = datetime.now()
            session.flush()
            stats['updated'] += 1
        else:
            stats['unchanged'] += 1

    if windows:
        for win in windows:
            ob_type, sub_type = classify_obligation(policy, win)
            _upsert(
                window_id=win.window_id,
                ob_type=ob_type,
                sub_type=sub_type,
                title=_build_title(policy, win, ob_type),
                open_at=win.open_at,
                due_at=win.close_at,
            )
        # 若用户在有窗口的政策上额外填写了目标截止日，单独维护一条 window_id IS NULL 记录
        if item.target_deadline is not None or force_due_refresh:
            ob_type_nw, sub_type_nw = classify_obligation(policy, None)
            existing_nw = (
                session.query(CalendarObligation)
                .filter(
                    CalendarObligation.tenant_id == item.tenant_id,
                    CalendarObligation.enterprise_id == item.enterprise_id,
                    CalendarObligation.policy_id == policy.policy_id,
                    CalendarObligation.obligation_type == ob_type_nw,
                    CalendarObligation.window_id.is_(None),
                )
                .first()
            )
            if item.target_deadline is not None or existing_nw is not None:
                _upsert(
                    window_id=None,
                    ob_type=ob_type_nw,
                    sub_type=sub_type_nw,
                    title=_build_title(policy, None, ob_type_nw),
                    open_at=policy.effective_from if ob_type_nw == 'mandatory_compliance' else None,
                    due_at=item.target_deadline,
                    allow_clear_due=force_due_refresh,
                )
    else:
        # 无窗口统一合并优先级：watchlist.target_deadline or policy.deadline，避免撞部分唯一索引
        ob_type, sub_type = classify_obligation(policy, None)
        merged_due = item.target_deadline or policy.deadline
        default_note = None
        if merged_due is None and ob_type == 'mandatory_compliance' and policy.effective_from is not None:
            default_note = f'施行起始日：{policy.effective_from.isoformat()}'
        _upsert(
            window_id=None,
            ob_type=ob_type,
            sub_type=sub_type,
            title=_build_title(policy, None, ob_type),
            open_at=policy.effective_from if ob_type == 'mandatory_compliance' else None,
            due_at=merged_due,
            default_note=default_note,
            allow_clear_due=force_due_refresh,
        )

    return stats


def _serialize_obligation(
    ob: CalendarObligation,
    pol: Optional[Policy],
    win: Optional[ApplicationWindow],
    as_of: date,
) -> dict[str, Any]:
    days_left, remind_level, remind_label = compute_remind_level(ob.due_at, as_of)
    window_phase = compute_window_phase(ob.open_at, ob.due_at, as_of)
    pol_status = ((pol.status if pol else None) or 'active').strip() or 'active'
    return {
        'id': int(ob.id),
        'policy_id': ob.policy_id,
        'policy_title': pol.title if pol else ob.title or '政策记录',
        'policy_status': pol_status,
        'policy_type': pol.policy_type if pol else None,
        'region_name': pol.region_name if pol else None,
        'document_no': pol.document_no if pol else None,
        'source_url': pol.source_url if pol else None,
        'effective_from': pol.effective_from.isoformat() if (pol and pol.effective_from) else None,
        'window_id': ob.window_id,
        'batch_no': win.batch_no if win else None,
        'title': ob.title or (pol.title if pol else '未命名事项'),
        'obligation_type': ob.obligation_type,
        'obligation_type_label': OBLIGATION_TYPE_LABELS.get(ob.obligation_type, ob.obligation_type),
        'sub_type': ob.sub_type,
        'sub_type_label': SUB_TYPE_LABELS.get(ob.sub_type or '', ob.sub_type or ''),
        'open_at': ob.open_at.isoformat() if ob.open_at else None,
        'due_at': ob.due_at.isoformat() if ob.due_at else None,
        'remind_at': ob.remind_at.isoformat() if ob.remind_at else None,
        'days_left': days_left,
        'remind_level': remind_level,
        'remind_label': remind_label,
        'window_phase': window_phase,
        'status': ob.status,
        'note': ob.note,
        'updated_at': ob.updated_at.isoformat() if ob.updated_at else None,
    }


def list_calendar_obligations(
    session: Session,
    tenant_id: int,
    *,
    as_of: Optional[date] = None,
    month: Optional[str] = None,
    obligation_type: Optional[str] = None,
    remind_level: Optional[str] = None,
    status: Optional[str] = None,
    profile_id: Optional[int] = None,
) -> dict[str, Any]:
    tid = int(tenant_id)
    ent, _prof = _resolve_target_profile(session, tid, profile_id=profile_id, require_confirmed=True)
    ref_date = as_of or date.today()
    norm_month = parse_month(month)

    if obligation_type and obligation_type not in VALID_OBLIGATION_TYPES:
        raise EnterpriseServiceError(422, 'invalid_obligation_type', '不支持的义务类别筛选')
    if remind_level and remind_level not in VALID_REMIND_LEVELS:
        raise EnterpriseServiceError(422, 'invalid_remind_level', '不支持的提醒级别筛选')
    if status and status not in VALID_CALENDAR_STATUSES:
        raise EnterpriseServiceError(422, 'invalid_calendar_status', '日历状态仅允许 pending / done / snoozed')

    rows = (
        session.query(CalendarObligation)
        .filter(
            CalendarObligation.tenant_id == tid,
            CalendarObligation.enterprise_id == ent.id,
        )
        .all()
    )
    pol_ids = list({r.policy_id for r in rows})
    win_ids = [r.window_id for r in rows if r.window_id]
    pol_map = {
        p.policy_id: p
        for p in (session.query(Policy).filter(Policy.policy_id.in_(pol_ids)).all() if pol_ids else [])
    }
    win_map = {
        w.window_id: w
        for w in (
            session.query(ApplicationWindow).filter(ApplicationWindow.window_id.in_(win_ids)).all()
            if win_ids else []
        )
    }

    serialized_all = [
        _serialize_obligation(ob, pol_map.get(ob.policy_id), win_map.get(ob.window_id or ''), ref_date)
        for ob in rows
    ]

    if norm_month:
        base_pool = [it for it in serialized_all if (it['due_at'] or '').startswith(norm_month)]
    else:
        base_pool = serialized_all

    counts = {
        'total': len(base_pool),
        'opportunity_window': 0,
        'mandatory_compliance': 0,
        'overdue': 0,
        'T-1': 0,
        'T-3': 0,
        'T-7': 0,
        'T-30': 0,
        'upcoming': 0,
        'no_due_date': 0,
        'pending': 0,
        'done': 0,
        'snoozed': 0,
    }
    for it in base_pool:
        if it['obligation_type'] in ('opportunity_window', 'mandatory_compliance'):
            counts[it['obligation_type']] += 1
        if it['status'] in ('pending', 'done', 'snoozed'):
            counts[it['status']] += 1
        # 已处理事项保留 days_left 参考值，但不计入待办红点预警
        if it['status'] != 'done':
            counts[it['remind_level']] += 1

    filtered = base_pool
    if obligation_type:
        filtered = [it for it in filtered if it['obligation_type'] == obligation_type]
    if remind_level:
        filtered = [it for it in filtered if it['remind_level'] == remind_level]
    if status:
        filtered = [it for it in filtered if it['status'] == status]

    filtered.sort(key=lambda it: (
        1 if it['status'] == 'done' else 0,
        _URGENCY_RANK.get(it['remind_level'], 9),
        it['due_at'] or '9999-12-31',
        it['policy_id'],
        it['id'],
    ))

    return {
        'enterprise_id': int(ent.id),
        'enterprise_name': ent.name,
        'as_of': ref_date.isoformat(),
        'month': norm_month,
        'counts': counts,
        'items': filtered,
        'total': len(filtered),
    }


def sync_calendar_obligations(
    session: Session,
    tenant_id: int,
    *,
    profile_id: Optional[int] = None,
    as_of: Optional[date] = None,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    tid = int(tenant_id)
    ent, _prof = _resolve_target_profile(session, tid, profile_id=profile_id, require_confirmed=True)
    ref_date = as_of or date.today()

    items = (
        session.query(WatchlistItem)
        .filter(WatchlistItem.tenant_id == tid, WatchlistItem.enterprise_id == ent.id)
        .order_by(WatchlistItem.id.asc())
        .all()
    )
    pol_ids = list({it.policy_id for it in items})
    pol_map = {
        p.policy_id: p
        for p in (session.query(Policy).filter(Policy.policy_id.in_(pol_ids)).all() if pol_ids else [])
    }

    agg = {'created': 0, 'updated': 0, 'unchanged': 0}
    for it in items:
        pol = pol_map.get(it.policy_id)
        if pol is None:
            continue
        one = sync_watchlist_item_obligations(session, it, pol, as_of=ref_date)
        agg['created'] += one['created']
        agg['updated'] += one['updated']
        agg['unchanged'] += one['unchanged']

    total = (
        session.query(CalendarObligation)
        .filter(
            CalendarObligation.tenant_id == tid,
            CalendarObligation.enterprise_id == ent.id,
        )
        .count()
    )

    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'user'),
        role=str((actor or {}).get('role') or 'user'),
        tenant_id=tid,
        action='calendar_sync',
        target=f'enterprise:{ent.id}',
        detail=json.dumps({**agg, 'total': total, 'as_of': ref_date.isoformat()}, ensure_ascii=False),
        created_at=datetime.now(),
    ))
    session.flush()

    actor_name = str((actor or {}).get('sub') or '').strip() or None
    if agg['created'] + agg['updated'] > 0 and actor_name:
        notify_by_username_safe(
            session,
            tenant_id=tid,
            username=actor_name,
            category='task_progress',
            title='申报日历已同步',
            content=f'已完成申报日历同步：新增 {agg["created"]} 项、更新 {agg["updated"]} 项（当前共 {total} 项）。',
            related_type='calendar',
            link_path='/calendar',
        )

    # 检测非现行关注政策与 T-1 / T-3 / overdue 紧急待办（严格按 dedupe_key 去重）
    for it in items:
        pol = pol_map.get(it.policy_id)
        if pol is None:
            continue
        pol_st = (pol.status or 'active').strip() or 'active'
        if pol_st != 'active':
            notify_watchlist_inactive_safe(
                session,
                tenant_id=tid,
                policy_id=pol.policy_id,
                policy_title=pol.title,
                policy_status=pol_st,
                actor_username=actor_name,
            )

    urgent_rows = (
        session.query(CalendarObligation)
        .filter(
            CalendarObligation.tenant_id == tid,
            CalendarObligation.enterprise_id == ent.id,
            CalendarObligation.status != 'done',
        )
        .all()
    )
    for ob in urgent_rows:
        _, r_level, _ = compute_remind_level(ob.due_at, ref_date)
        if r_level in ('T-1', 'T-3', 'overdue'):
            pol = pol_map.get(ob.policy_id)
            notify_calendar_urgent_safe(
                session,
                tenant_id=tid,
                obligation_id=int(ob.id),
                policy_title=(pol.title if pol is not None else (ob.title or '申报事项')),
                remind_level=r_level,
                actor_username=actor_name,
            )

    return {
        'as_of': ref_date.isoformat(),
        'created': agg['created'],
        'updated': agg['updated'],
        'unchanged': agg['unchanged'],
        'total': int(total),
    }


def update_calendar_obligation(
    session: Session,
    tenant_id: int,
    obligation_id: int,
    *,
    status: Optional[str] = None,
    due_at: Optional[date] = None,
    has_due_at: bool = False,
    note: Optional[str] = None,
    has_note: bool = False,
    as_of: Optional[date] = None,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    tid = int(tenant_id)
    ob = (
        session.query(CalendarObligation)
        .filter(CalendarObligation.id == int(obligation_id), CalendarObligation.tenant_id == tid)
        .first()
    )
    if ob is None:
        raise EnterpriseServiceError(404, 'calendar_obligation_not_found', '未找到指定的日历义务记录')

    ref_date = as_of or date.today()
    changes: dict[str, Any] = {}

    if status is not None:
        clean_status = status.strip()
        if clean_status not in VALID_CALENDAR_STATUSES:
            raise EnterpriseServiceError(422, 'invalid_calendar_status', '状态仅允许 pending / done / snoozed')
        if ob.status != clean_status:
            changes['status'] = {'from': ob.status, 'to': clean_status}
            ob.status = clean_status

    if has_due_at and ob.due_at != due_at:
        changes['due_at'] = {
            'from': ob.due_at.isoformat() if ob.due_at else None,
            'to': due_at.isoformat() if due_at else None,
        }
        ob.due_at = due_at
        ob.remind_at = _compute_remind_at(due_at)
        _, lvl, _ = compute_remind_level(due_at, ref_date)
        ob.remind_level = lvl

    if has_note and ob.note != note:
        changes['note'] = {'from': ob.note, 'to': note}
        ob.note = note

    if changes:
        ob.updated_at = datetime.now()
        session.add(AuditLog(
            user_name=str((actor or {}).get('sub') or 'user'),
            role=str((actor or {}).get('role') or 'user'),
            tenant_id=tid,
            action='calendar_obligation_update',
            target=f'calendar:{ob.id}',
            detail=json.dumps(changes, ensure_ascii=False),
            created_at=datetime.now(),
        ))
        session.flush()

    pol = session.get(Policy, ob.policy_id)
    win = session.get(ApplicationWindow, ob.window_id) if ob.window_id else None
    return _serialize_obligation(ob, pol, win, ref_date)
