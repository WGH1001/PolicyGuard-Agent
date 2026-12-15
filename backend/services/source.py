# -*- coding: utf-8 -*-
"""C3 · 官方来源台账治理与连通性检查服务。

铁律：
1. 写操作与检查仅限 admin（由路由层守卫，服务层写审计）；
2. 登记与编辑修改 source_url 必过 core.source_guard.validate_source_url；
3. 连通检查失败时绝不覆盖 last_checked 与 last_success_at；
4. 库模块严禁向标准输出打印调试信息。
"""
from __future__ import annotations

from datetime import date, datetime
import json
import re
from typing import Any, Callable, Optional
from uuid import uuid4

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.models import AuditLog, Policy, PolicySource
from backend.services.enterprise import EnterpriseServiceError
from core.source_guard import SourceGuardError, probe_source_url, validate_source_url

VALID_SOURCE_STATUSES = ('active', 'disabled')
_SOURCE_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_\-]{1,62}$')


def _serialize_source(src: PolicySource, policy_count: int = 0) -> dict[str, Any]:
    return {
        'source_id': src.source_id,
        'source_name': src.source_name,
        'source_type': src.source_type,
        'publisher': src.publisher,
        'source_url': src.source_url,
        'access_mode': src.access_mode,
        'level': src.level,
        'region_scope': src.region_scope,
        'owner': src.owner,
        'status': (src.status or 'active').strip() or 'active',
        'update_frequency': src.update_frequency,
        'last_checked': src.last_checked.isoformat() if src.last_checked else None,
        'last_check_status': src.last_check_status,
        'last_check_error': src.last_check_error,
        'last_checked_at': src.last_checked_at.isoformat() if src.last_checked_at else None,
        'last_success_at': src.last_success_at.isoformat() if src.last_success_at else None,
        'notes': src.notes,
        'origin': src.origin,
        'policy_count': int(policy_count),
        'created_at': src.created_at.isoformat() if src.created_at else None,
        'updated_at': src.updated_at.isoformat() if src.updated_at else None,
    }


def list_sources(
    session: Session,
    *,
    level: Optional[str] = None,
    status: Optional[str] = None,
    origin: Optional[str] = None,
    keyword: Optional[str] = None,
) -> dict[str, Any]:
    query = session.query(PolicySource)
    if level and level.strip():
        query = query.filter(PolicySource.level == level.strip())
    if status and status.strip():
        query = query.filter(PolicySource.status == status.strip())
    if origin and origin.strip():
        query = query.filter(PolicySource.origin == origin.strip())

    rows = query.order_by(PolicySource.level.asc(), PolicySource.source_id.asc()).all()

    count_rows = (
        session.query(Policy.source_id, func.count(Policy.policy_id))
        .group_by(Policy.source_id)
        .all()
    )
    cnt_map = {str(sid): int(cnt) for sid, cnt in count_rows if sid}

    items = [_serialize_source(r, cnt_map.get(r.source_id, 0)) for r in rows]
    if keyword and keyword.strip():
        kw = keyword.strip().lower()
        items = [
            it for it in items
            if kw in (it['source_name'] or '').lower()
            or kw in (it['publisher'] or '').lower()
            or kw in (it['region_scope'] or '').lower()
            or kw in (it['source_url'] or '').lower()
            or kw in (it['owner'] or '').lower()
        ]

    counts = {
        'total': len(items),
        'active': sum(1 for it in items if it['status'] == 'active'),
        'disabled': sum(1 for it in items if it['status'] == 'disabled'),
        'check_ok': sum(1 for it in items if it['last_check_status'] == 'ok'),
        'check_alert': sum(
            1 for it in items
            if it['last_check_status'] and it['last_check_status'] != 'ok'
        ),
    }
    return {'items': items, 'total': len(items), 'counts': counts}


def create_source(
    session: Session,
    *,
    source_name: str,
    source_id: Optional[str] = None,
    source_type: Optional[str] = None,
    publisher: Optional[str] = None,
    source_url: Optional[str] = None,
    access_mode: Optional[str] = None,
    level: Optional[str] = None,
    region_scope: Optional[str] = None,
    owner: Optional[str] = None,
    status: str = 'active',
    update_frequency: Optional[str] = None,
    notes: Optional[str] = None,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    clean_name = (source_name or '').strip()
    if not clean_name:
        raise EnterpriseServiceError(422, 'required_field_missing', '来源名称不能为空')

    clean_status = (status or 'active').strip() or 'active'
    if clean_status not in VALID_SOURCE_STATUSES:
        raise EnterpriseServiceError(422, 'invalid_source_status', '来源状态仅允许 active / disabled')

    clean_url: Optional[str] = None
    if source_url is not None and str(source_url).strip():
        try:
            clean_url = validate_source_url(source_url)
        except SourceGuardError as exc:
            raise EnterpriseServiceError(exc.status_code, exc.code, exc.message) from exc

    if source_id and str(source_id).strip():
        sid = str(source_id).strip()
        if not _SOURCE_ID_RE.fullmatch(sid):
            raise EnterpriseServiceError(422, 'invalid_source_id', '来源编号格式不合法（仅允许字母/数字/下划线/短横线）')
        if session.get(PolicySource, sid) is not None:
            raise EnterpriseServiceError(409, 'source_already_exists', '该来源编号已存在')
    else:
        sid = f'SRC-MAN-{uuid4().hex[:8].upper()}'

    now = datetime.now()
    src = PolicySource(
        source_id=sid,
        source_name=clean_name,
        source_type=(source_type.strip() if source_type and source_type.strip() else '官方门户'),
        publisher=(publisher.strip() if publisher and publisher.strip() else None),
        source_url=clean_url,
        access_mode=(access_mode.strip() if access_mode and access_mode.strip() else 'manual_import'),
        level=(level.strip() if level and level.strip() else 'provincial'),
        region_scope=(region_scope.strip() if region_scope and region_scope.strip() else None),
        owner=(owner.strip() if owner and owner.strip() else None),
        status=clean_status,
        update_frequency=(update_frequency.strip() if update_frequency and update_frequency.strip() else None),
        notes=(notes.strip() if notes and notes.strip() else None),
        origin='manual_ledger',
        created_at=now,
        updated_at=now,
    )
    session.add(src)
    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'admin'),
        role=str((actor or {}).get('role') or 'admin'),
        tenant_id=(actor or {}).get('tenant_id'),
        action='source_create',
        target=f'source:{sid}',
        detail=json.dumps({'source_name': clean_name, 'source_url': clean_url}, ensure_ascii=False),
        created_at=now,
    ))
    session.flush()
    return _serialize_source(src, 0)


def update_source(
    session: Session,
    source_id: str,
    *,
    fields: dict[str, Any],
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    src = session.get(PolicySource, (source_id or '').strip())
    if src is None:
        raise EnterpriseServiceError(404, 'source_not_found', '未找到指定的来源台账')

    changes: dict[str, Any] = {}
    if 'source_url' in fields:
        raw_url = fields['source_url']
        if raw_url is None or not str(raw_url).strip():
            new_url = None
        else:
            try:
                new_url = validate_source_url(str(raw_url))
            except SourceGuardError as exc:
                raise EnterpriseServiceError(exc.status_code, exc.code, exc.message) from exc
        if src.source_url != new_url:
            changes['source_url'] = {'from': src.source_url, 'to': new_url}
            src.source_url = new_url

    if 'status' in fields and fields['status'] is not None:
        st = str(fields['status']).strip()
        if st not in VALID_SOURCE_STATUSES:
            raise EnterpriseServiceError(422, 'invalid_source_status', '来源状态仅允许 active / disabled')
        if src.status != st:
            changes['status'] = {'from': src.status, 'to': st}
            src.status = st

    for key in ('source_name', 'source_type', 'publisher', 'access_mode', 'level', 'region_scope', 'owner', 'update_frequency', 'notes'):
        if key not in fields:
            continue
        val = fields[key]
        cleaned = str(val).strip() if isinstance(val, str) and val.strip() else None
        if key == 'source_name' and not cleaned:
            raise EnterpriseServiceError(422, 'required_field_missing', '来源名称不能为空')
        if getattr(src, key) != cleaned:
            changes[key] = {'from': getattr(src, key), 'to': cleaned}
            setattr(src, key, cleaned)

    if changes:
        now = datetime.now()
        src.updated_at = now
        session.add(AuditLog(
            user_name=str((actor or {}).get('sub') or 'admin'),
            role=str((actor or {}).get('role') or 'admin'),
            tenant_id=(actor or {}).get('tenant_id'),
            action='source_update',
            target=f'source:{src.source_id}',
            detail=json.dumps(changes, ensure_ascii=False),
            created_at=now,
        ))
        session.flush()

    pol_cnt = session.query(func.count(Policy.policy_id)).filter(Policy.source_id == src.source_id).scalar() or 0
    return _serialize_source(src, int(pol_cnt))


def check_source_connectivity(
    session: Session,
    source_id: str,
    *,
    actor: Optional[dict[str, Any]] = None,
    resolver: Optional[Callable[[str], list[str]]] = None,
    http_client_factory: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    """执行单源连通性检查；失败时保留 last_checked 与 last_success_at。"""
    src = session.get(PolicySource, (source_id or '').strip())
    if src is None:
        raise EnterpriseServiceError(404, 'source_not_found', '未找到指定的来源台账')
    if (src.status or 'active').strip() == 'disabled':
        raise EnterpriseServiceError(409, 'source_disabled', '该来源已停用，启用后再执行连通性检查')
    if not (src.source_url or '').strip():
        raise EnterpriseServiceError(422, 'unsafe_source_url', '该来源未登记 URL，无法执行连通性检查')

    result = probe_source_url(
        src.source_url,
        resolver=resolver,
        http_client_factory=http_client_factory,
    )
    now = datetime.now()
    src.last_checked_at = now
    src.last_check_status = result['status']
    src.last_check_error = result['error']
    # 关键护栏：仅在成功时更新 last_checked 与 last_success_at，失败完整保留上次成功记录
    if result['ok']:
        src.last_checked = date.today()
        src.last_success_at = now
    src.updated_at = now

    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'admin'),
        role=str((actor or {}).get('role') or 'admin'),
        tenant_id=(actor or {}).get('tenant_id'),
        action='source_check',
        target=f'source:{src.source_id}',
        detail=json.dumps({
            'ok': result['ok'],
            'status': result['status'],
            'http_status': result['http_status'],
            'error': result['error'],
        }, ensure_ascii=False),
        created_at=now,
    ))
    session.flush()

    pol_cnt = session.query(func.count(Policy.policy_id)).filter(Policy.source_id == src.source_id).scalar() or 0
    return {
        'ok': bool(result['ok']),
        'check_status': result['status'],
        'http_status': result['http_status'],
        'error': result['error'],
        'source': _serialize_source(src, int(pol_cnt)),
    }
