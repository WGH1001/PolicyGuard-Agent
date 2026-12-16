# -*- coding: utf-8 -*-
"""C8.5b · 租户字典管理服务（功能分类 / 部门 / 职位）与只读核心字典实时统计。"""
from __future__ import annotations

from datetime import datetime
import re
from typing import Any, Optional
import uuid

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.models import (
    ApplicationWindow,
    AuditLog,
    Industry,
    Policy,
    Region,
    TenantDictionary,
)
from backend.services.dictionary import ALLOWED_POLICY_TYPES
from backend.services.enterprise import EnterpriseServiceError

VALID_DICT_TYPES = ('feature_category', 'department', 'position')
DICT_TYPE_LABELS = {
    'feature_category': '功能分类',
    'department': '部门分组',
    'position': '职位分组',
}
_CODE_RE = re.compile(r'^[A-Za-z0-9_-]{1,32}$')


def _serialize(row: TenantDictionary) -> dict[str, Any]:
    return {
        'dict_id': row.dict_id,
        'dict_type': row.dict_type,
        'dict_type_label': DICT_TYPE_LABELS.get(row.dict_type, row.dict_type),
        'code': row.code,
        'label': row.label,
        'description': row.description,
        'sort_order': int(row.sort_order or 0),
        'enabled': bool(row.enabled),
        'created_by': row.created_by,
        'created_at': row.created_at.isoformat() if row.created_at else None,
        'updated_at': row.updated_at.isoformat() if row.updated_at else None,
    }


def _validate_dict_type(raw: str) -> str:
    cleaned = (raw or '').strip()
    if cleaned not in VALID_DICT_TYPES:
        raise EnterpriseServiceError(422, 'invalid_dictionary_type', f'不支持的字典类型：{cleaned}')
    return cleaned


def _validate_code(raw: str) -> str:
    cleaned = (raw or '').strip()
    if not _CODE_RE.fullmatch(cleaned):
        raise EnterpriseServiceError(422, 'invalid_dictionary_code', '字典编码仅允许 1~32 位字母、数字、下划线或短横线')
    return cleaned


def _write_audit(session: Session, actor: Optional[dict[str, Any]], tenant_id: int, action: str, target: str, detail: str) -> None:
    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'admin'),
        role=str((actor or {}).get('role') or 'admin'),
        tenant_id=int(tenant_id),
        category='permission_change',
        action=action,
        target=target,
        detail=detail,
        created_at=datetime.now(),
    ))


CORE_DICT_LABELS = {
    'regions': '标准地区编码',
    'industries': '国标行业分类',
    'policy_types': '受控政策类型',
    'application_windows': '申报窗口期',
}


def get_dictionary_summary(session: Session) -> dict[str, Any]:
    """实时统计核心业务只读字典行数（绝不写死静态数字）。"""
    regions = int(session.query(func.count(Region.region_code)).scalar() or 0)
    industries = int(
        session.query(func.count(Industry.industry_code))
        .filter(Industry.is_selectable.is_(True))
        .scalar()
        or 0
    )
    policy_types = len(ALLOWED_POLICY_TYPES)
    application_windows = int(session.query(func.count(ApplicationWindow.window_id)).scalar() or 0)
    return {
        'regions': regions,
        'industries': industries,
        'policy_types': policy_types,
        'application_windows': application_windows,
    }


def list_core_dictionary_items(session: Session, kind: str) -> dict[str, Any]:
    """只读返回四类核心业务字典明细（regions / industries / policy_types / application_windows）。"""
    clean_kind = (kind or '').strip().lower()
    if clean_kind not in CORE_DICT_LABELS:
        raise EnterpriseServiceError(
            422,
            'invalid_core_dictionary_kind',
            f'不支持的核心字典类别：{clean_kind or "空"}',
        )

    items: list[dict[str, Any]] = []
    if clean_kind == 'regions':
        rows = session.query(Region).order_by(Region.region_code.asc()).all()
        items = [
            {
                'code': r.region_code,
                'name': r.region_name,
                'level': r.level,
                'parent_code': r.parent_code,
            }
            for r in rows
        ]
    elif clean_kind == 'industries':
        rows = (
            session.query(Industry)
            .filter(Industry.is_selectable.is_(True))
            .order_by(Industry.industry_code.asc())
            .all()
        )
        items = [
            {
                'code': r.industry_code,
                'name': r.industry_name,
                'parent_code': r.parent_code,
                'aliases': r.aliases,
            }
            for r in rows
        ]
    elif clean_kind == 'policy_types':
        count_rows = (
            session.query(Policy.policy_type, func.count(Policy.policy_id))
            .group_by(Policy.policy_type)
            .all()
        )
        counts = {str(pt): int(cnt or 0) for pt, cnt in count_rows if pt}
        items = [
            {
                'code': pt,
                'name': pt,
                'policy_count': counts.get(pt, 0),
            }
            for pt in ALLOWED_POLICY_TYPES
        ]
    else:  # application_windows
        rows = (
            session.query(ApplicationWindow, Policy.title, Policy.status)
            .join(Policy, ApplicationWindow.policy_id == Policy.policy_id)
            .order_by(ApplicationWindow.close_at.asc(), ApplicationWindow.window_id.asc())
            .all()
        )
        items = [
            {
                'window_id': w.window_id,
                'policy_id': w.policy_id,
                'policy_title': p_title,
                'batch_no': w.batch_no,
                'open_at': w.open_at.isoformat() if w.open_at else None,
                'close_at': w.close_at.isoformat() if w.close_at else None,
                'policy_status': p_status,
            }
            for w, p_title, p_status in rows
        ]

    return {
        'kind': clean_kind,
        'label': CORE_DICT_LABELS[clean_kind],
        'total': len(items),
        'items': items,
    }


def list_dictionaries(
    session: Session,
    tenant_id: int,
    *,
    dict_type: Optional[str] = None,
    include_disabled: bool = False,
) -> list[dict[str, Any]]:
    q = session.query(TenantDictionary).filter(TenantDictionary.tenant_id == int(tenant_id))
    if dict_type and dict_type.strip():
        q = q.filter(TenantDictionary.dict_type == _validate_dict_type(dict_type))
    if not include_disabled:
        q = q.filter(TenantDictionary.enabled.is_(True))
    rows = q.order_by(TenantDictionary.dict_type.asc(), TenantDictionary.sort_order.asc(), TenantDictionary.id.asc()).all()
    return [_serialize(r) for r in rows]


def create_dictionary(
    session: Session,
    tenant_id: int,
    *,
    dict_type: str,
    code: str,
    label: str,
    description: Optional[str] = None,
    sort_order: int = 0,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    tid = int(tenant_id)
    clean_type = _validate_dict_type(dict_type)
    clean_code = _validate_code(code)
    clean_label = (label or '').strip()
    if not clean_label or len(clean_label) > 64:
        raise EnterpriseServiceError(422, 'invalid_dictionary_label', '字典名称需为 1~64 个字符')
    clean_desc = (description.strip()[:256] if isinstance(description, str) and description.strip() else None)

    dup = (
        session.query(TenantDictionary.id)
        .filter(
            TenantDictionary.tenant_id == tid,
            TenantDictionary.dict_type == clean_type,
            TenantDictionary.code == clean_code,
        )
        .first()
    )
    if dup is not None:
        raise EnterpriseServiceError(409, 'dictionary_code_exists', f'编码「{clean_code}」在该字典下已存在')

    now = datetime.now()
    row = TenantDictionary(
        dict_id=f'dict_{uuid.uuid4().hex[:12]}',
        tenant_id=tid,
        dict_type=clean_type,
        code=clean_code,
        label=clean_label,
        description=clean_desc,
        sort_order=int(sort_order or 0),
        enabled=True,
        created_by=str((actor or {}).get('sub') or 'admin'),
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    session.flush()
    _write_audit(
        session,
        actor,
        tid,
        'dictionary_create',
        row.dict_id,
        f'type={clean_type}, code={clean_code}, label={clean_label}',
    )
    session.flush()
    return _serialize(row)


def update_dictionary(
    session: Session,
    tenant_id: int,
    dict_id: str,
    *,
    label: Optional[str] = None,
    description: Optional[str] = None,
    has_description: bool = False,
    sort_order: Optional[int] = None,
    enabled: Optional[bool] = None,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    tid = int(tenant_id)
    row = (
        session.query(TenantDictionary)
        .filter(TenantDictionary.dict_id == (dict_id or '').strip(), TenantDictionary.tenant_id == tid)
        .first()
    )
    if row is None:
        raise EnterpriseServiceError(404, 'dictionary_not_found', '字典项不存在')

    if label is not None:
        clean_label = label.strip()
        if not clean_label or len(clean_label) > 64:
            raise EnterpriseServiceError(422, 'invalid_dictionary_label', '字典名称需为 1~64 个字符')
        row.label = clean_label
    if has_description:
        row.description = (description.strip()[:256] if isinstance(description, str) and description.strip() else None)
    if sort_order is not None:
        row.sort_order = int(sort_order)
    if enabled is not None:
        row.enabled = bool(enabled)
    row.updated_at = datetime.now()
    _write_audit(
        session,
        actor,
        tid,
        'dictionary_update',
        row.dict_id,
        f'type={row.dict_type}, code={row.code}, label={row.label}, enabled={row.enabled}',
    )
    session.flush()
    return _serialize(row)


def toggle_dictionary(
    session: Session,
    tenant_id: int,
    dict_id: str,
    *,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    tid = int(tenant_id)
    row = (
        session.query(TenantDictionary)
        .filter(TenantDictionary.dict_id == (dict_id or '').strip(), TenantDictionary.tenant_id == tid)
        .first()
    )
    if row is None:
        raise EnterpriseServiceError(404, 'dictionary_not_found', '字典项不存在')
    row.enabled = not bool(row.enabled)
    row.updated_at = datetime.now()
    _write_audit(
        session,
        actor,
        tid,
        'dictionary_toggle',
        row.dict_id,
        f'type={row.dict_type}, code={row.code}, enabled={row.enabled}',
    )
    session.flush()
    return _serialize(row)


def validate_user_group_codes(
    session: Session,
    tenant_id: int,
    *,
    department_code: Optional[str] = None,
    position_code: Optional[str] = None,
) -> tuple[Optional[str], Optional[str]]:
    """校验用户绑定的部门/职位编码必须属于目标租户且处于启用态。"""
    tid = int(tenant_id)
    out: list[Optional[str]] = []
    for dtype, raw_code, label in (
        ('department', department_code, '部门'),
        ('position', position_code, '职位'),
    ):
        cleaned = (raw_code or '').strip() if isinstance(raw_code, str) else ''
        if not cleaned:
            out.append(None)
            continue
        found = (
            session.query(TenantDictionary.id)
            .filter(
                TenantDictionary.tenant_id == tid,
                TenantDictionary.dict_type == dtype,
                TenantDictionary.code == cleaned,
                TenantDictionary.enabled.is_(True),
            )
            .first()
        )
        if found is None:
            raise EnterpriseServiceError(
                422,
                'invalid_dictionary_code',
                f'所选{label}编码「{cleaned}」不存在、已停用或不属于目标租户',
            )
        out.append(cleaned)
    return out[0], out[1]


def load_dictionary_label_map(session: Session, tenant_ids: set[int]) -> dict[tuple[int, str, str], str]:
    if not tenant_ids:
        return {}
    rows = (
        session.query(TenantDictionary.tenant_id, TenantDictionary.dict_type, TenantDictionary.code, TenantDictionary.label)
        .filter(
            TenantDictionary.tenant_id.in_(list(tenant_ids)),
            TenantDictionary.dict_type.in_(('department', 'position')),
        )
        .all()
    )
    return {(int(tid), str(dt), str(c)): str(lbl) for tid, dt, c, lbl in rows}
