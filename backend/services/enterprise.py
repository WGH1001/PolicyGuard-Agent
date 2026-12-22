# -*- coding: utf-8 -*-
"""C2 企业档案、20 上限、单激活、敏感字段拒收与双轨智能建档服务。

铁律：
1. 所有函数首参 tenant_id 必须来自已鉴权 token，严禁使用默认租户或硬编码租户；
2. 跨租户一律返回 None 或抛 404 enterprise_not_found，不得泄露存在性；
3. 同一租户同时 ≤1 个激活企业（不设未归档企业数量硬上限）；
4. 严禁采集财务报表、人员明细、社保、审计报告、证件原件等敏感字段；
5. smart_intake 双轨：无 Key → mode='dictionary'；有 Key 但失败 → mode='dictionary_fallback'；
   成功 → mode='llm' 且结果经字典与白名单校验；不自动落库、不自动确认。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from datetime import datetime
import json
import os
import re
from typing import Any, Mapping, Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.models import AuditLog, Enterprise, EnterpriseProfile, Tenant
from backend.services import dictionary as dict_svc
from backend.services.llm_usage import attach_llm_usage_hook, record_usage_fallback
from core import llm_gateway
from core.privacy_sanitizer import sanitize_text

LLM_INTAKE_TIMEOUT_SECONDS = 15.0
LLM_INTRO_BUDGET_CHARS = 12000
MAX_NAME_CHARS = 256

# 敏感键精准拦截规则（不误伤 employee_count；C2 白名单另有 extra='forbid'）
_SENSITIVE_KEY_EXACT = frozenset({
    'financial', 'financials', 'financial_report', 'financial_reports',
    'financial_statement', 'financial_statements', 'finance', 'balance_sheet',
    'income_statement', 'cash_flow', 'rd_ledger', 'rd_auxiliary_ledger',
    'revenue', 'annual_revenue', 'profit', 'net_profit', 'tax', 'tax_amount',
    'tax_payment', 'tax_return', 'salary', 'salaries', 'wage', 'wages',
    'payroll', 'compensation', 'employee_details', 'employee_detail',
    'employee_list', 'employee_roster', 'employee_info', 'employee_records',
    'staff_details', 'staff_detail', 'staff_list', 'staff_roster',
    'social_security', 'social_insurance', 'provident_fund', 'housing_fund',
    'audit', 'audit_report', 'audit_reports', 'id_card', 'id_number',
    'identity_card', 'bank', 'bank_account', 'bank_card', 'account_number',
    'password', 'passwd', 'pwd', 'secret', 'api_key', 'certificate_original',
    'ip_certificate_original', 'patent_original', 'application_original',
    'application_materials', 'declaration_original', 'attachment',
    'attachments', 'file', 'files', 'upload', 'uploads', 'ocr', 'ocr_text',
    'phone', 'mobile', 'telephone', 'email', 'mail',
    'birthday', 'birth_date', 'date_of_birth', 'home_address', 'address',
})

_SENSITIVE_KEY_SUBSTRINGS = (
    'financial', 'revenue', 'profit', 'salary', 'payroll', 'social_security',
    'provident_fund', 'audit_report', 'id_card', 'identity_card', 'bank_account',
    'bank_card', 'password', 'certificate_original', 'application_original',
    'employee_detail', 'employee_list', 'employee_roster', 'staff_detail',
    'staff_list', 'rd_ledger',
    'phone', 'mobile', 'telephone', 'email', 'birthday', 'birth_date',
    'date_of_birth', 'home_address',
    '财务', '财报', '研发辅助账', '营收', '营业收入', '利润', '纳税', '税额',
    '工资', '薪酬', '薪资', '员工明细', '人员明细', '人员花名册', '花名册',
    '社保', '五险一金', '公积金', '审计报告', '审计', '身份证', '银行卡',
    '银行账号', '开户行', '账号密码', '密码', '证书原件', '知产原件',
    '专利原件', '申报材料', '申报原件', '附件', '上传文件',
    '手机号', '联系电话', '电子邮箱', '邮箱', '出生日期', '个人住址', '家庭住址',
)

ALLOWED_SUBJECT_TYPES = frozenset({'enterprise', 'research_team'})
DEMO_RESEARCH_TEAM_NAME = '北京交通大学工业互联网安全研究中心'
_RESEARCH_META_STR_LIMITS: dict[str, int] = {
    'institution': 256,
    'leader_name': 64,
    'leader_title': 128,
}
_RESEARCH_META_LIST_KEYS: tuple[str, ...] = (
    'research_fields',
    'academic_roles',
    'prior_projects',
    'awards',
    'collab_enterprises',
    'secondary_regions',
)
_ALLOWED_RESEARCH_META_KEYS = frozenset({
    *_RESEARCH_META_STR_LIMITS.keys(),
    *_RESEARCH_META_LIST_KEYS,
})
_REGION_CODE_6_RE = re.compile(r'^\d{6}$')

_ALLOWED_ENTERPRISE_CREATE_KEYS = frozenset({
    'name', 'subject_type', 'region_code', 'industry_code', 'scale',
    'policy_types', 'keywords', 'qualifications', 'research_meta', 'attributes',
})
_ALLOWED_ENTERPRISE_UPDATE_KEYS = frozenset({
    'name', 'subject_type', 'region_code', 'industry_code', 'scale',
    'policy_types', 'keywords', 'qualifications', 'research_meta', 'attributes',
})
_ALLOWED_SMART_INTAKE_KEYS = frozenset({'name', 'intro'})
_ALLOWED_PROFILE_CONFIRM_KEYS = frozenset({
    'subject_type', 'region_code', 'industry_code', 'scale',
    'policy_types', 'keywords', 'qualifications', 'research_meta', 'attributes',
})
_ALLOWED_ATTRIBUTE_STATES = frozenset({
    dict_svc.ATTR_KNOWN,
    dict_svc.ATTR_UNKNOWN,
    dict_svc.ATTR_NOT_APPLICABLE,
})
_ALLOWED_ATTRIBUTE_KEYS = frozenset({
    'region_code', 'industry_code', 'scale', 'policy_types',
    'keywords', 'qualifications', 'employee_count', 'unified_social_credit_code',
})

_SEED_DISABLED_VALUES = frozenset({'0', 'false', 'no', 'off'})
_JSON_FENCE_RE = re.compile(r'^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$', re.DOTALL | re.IGNORECASE)


class EnterpriseServiceError(Exception):
    """带 HTTP 状态码与稳定错误码的业务异常。"""

    def __init__(self, status_code: int, code: str, message: str):
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(message)


def _norm_key(raw_key: Any) -> str:
    return str(raw_key or '').strip().lower()


def _is_sensitive_key(raw_key: Any) -> bool:
    norm = _norm_key(raw_key)
    if not norm:
        return False
    if norm in _SENSITIVE_KEY_EXACT:
        return True
    if norm == 'tax' or norm.startswith('tax_') or norm.endswith('_tax'):
        return True
    if norm == 'audit' or norm.startswith('audit_') or norm.endswith('_audit'):
        return True
    return any(tok in norm for tok in _SENSITIVE_KEY_SUBSTRINGS)


def _find_forbidden_keys(data: Any) -> tuple[Optional[str], Optional[str]]:
    """递归检查 JSON 结构中的 tenant_id 与敏感键。"""
    if isinstance(data, dict):
        for key, value in data.items():
            norm = _norm_key(key)
            if norm == 'tenant_id':
                return 'tenant_id_not_allowed', '不允许在请求中传入 tenant_id，租户身份由登录凭据决定'
            if _is_sensitive_key(key):
                return 'sensitive_field_rejected', '禁止采集财务、人员明细、社保、审计、证件或附件等敏感字段'
            found_code, found_msg = _find_forbidden_keys(value)
            if found_code:
                return found_code, found_msg
    elif isinstance(data, list):
        for item in data:
            found_code, found_msg = _find_forbidden_keys(item)
            if found_code:
                return found_code, found_msg
    return None, None


def validate_raw_payload(
    payload: Any,
    *,
    allowed_keys: frozenset[str],
    query_params: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """前置校验 query 与 JSON body：拦截 tenant_id、敏感字段与非白名单字段。"""
    if query_params:
        for qk in query_params.keys():
            if _norm_key(qk) == 'tenant_id':
                raise EnterpriseServiceError(
                    422, 'tenant_id_not_allowed',
                    '不允许在查询参数中传入 tenant_id，租户身份由登录凭据决定',
                )
    if not isinstance(payload, dict):
        raise EnterpriseServiceError(422, 'invalid_payload', '请求体必须是 JSON 对象')

    err_code, err_msg = _find_forbidden_keys(payload)
    if err_code and err_msg:
        raise EnterpriseServiceError(422, err_code, err_msg)

    unknown_keys = sorted(str(k) for k in payload.keys() if str(k) not in allowed_keys)
    if unknown_keys:
        raise EnterpriseServiceError(
            422, 'field_not_allowed',
            f'包含不支持的字段：{", ".join(unknown_keys)}',
        )
    return payload


def _require_tenant_id(tenant_id: Any) -> int:
    if tenant_id is None:
        raise EnterpriseServiceError(401, 'tenant_missing', '登录凭据缺少租户信息')
    return int(tenant_id)


def _lock_tenant(session: Session, tenant_id: int) -> Tenant:
    """事务内锁定租户行（PG 使用 FOR UPDATE；SQLite 使用库级写锁）。"""
    query = session.query(Tenant).filter(Tenant.id == tenant_id)
    bind = session.get_bind()
    if bind is not None and getattr(bind.dialect, 'name', '') == 'postgresql':
        query = query.with_for_update()
    tenant = query.first()
    if tenant is None:
        raise EnterpriseServiceError(404, 'tenant_not_found', '所属租户不存在')
    return tenant


def _write_audit(
    session: Session,
    *,
    tenant_id: int,
    actor: Optional[dict],
    action: str,
    target: str,
    detail: dict[str, Any],
) -> None:
    """在同一事务内追加审计记录（绝不写入敏感值或完整 intro）。"""
    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'system'),
        role=str((actor or {}).get('role') or 'system'),
        tenant_id=tenant_id,
        action=action,
        target=target,
        detail=json.dumps(detail, ensure_ascii=False),
        created_at=datetime.now(),
    ))


def _ensure_str_list(raw: Any, field_label: str, *, max_len: Optional[int] = None) -> list[str]:
    _ = max_len
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise EnterpriseServiceError(422, 'invalid_field', f'{field_label}必须是字符串列表')
    cleaned = [x.strip() for x in raw if x and x.strip()]
    seen: set[str] = set()
    deduped: list[str] = []
    for item in cleaned:
        if len(item) > 64:
            raise EnterpriseServiceError(422, 'invalid_field', f'{field_label}单项长度不能超过 64 字符')
        if item not in seen:
            seen.add(item)
            deduped.append(item)
    return deduped


def _validate_clean_name(raw: Any) -> str:
    if not isinstance(raw, str):
        raise EnterpriseServiceError(422, 'invalid_name', '企业名称不能为空')
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > MAX_NAME_CHARS:
        raise EnterpriseServiceError(422, 'invalid_name', f'企业名称长度须在 1~{MAX_NAME_CHARS} 字符之间')
    return cleaned


def _validate_subject_type(raw: Any, *, default: str = 'enterprise') -> str:
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise EnterpriseServiceError(422, 'invalid_subject_type', '主体类型仅支持 enterprise 或 research_team')
    cleaned = raw.strip().lower()
    if not cleaned:
        return default
    if cleaned not in ALLOWED_SUBJECT_TYPES:
        raise EnterpriseServiceError(422, 'invalid_subject_type', '主体类型仅支持 enterprise 或 research_team')
    return cleaned


def _validate_research_meta(session: Session, raw: Any) -> Optional[dict[str, Any]]:
    """严格 9 键公开学术/团队元数据白名单校验（拦截个人隐私与未知键）。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise EnterpriseServiceError(422, 'invalid_research_meta', 'research_meta 必须是 JSON 对象')

    err_code, err_msg = _find_forbidden_keys(raw)
    if err_code and err_msg:
        raise EnterpriseServiceError(422, err_code, err_msg)

    unknown = sorted(str(k) for k in raw.keys() if str(k) not in _ALLOWED_RESEARCH_META_KEYS)
    if unknown:
        raise EnterpriseServiceError(
            422,
            'field_not_allowed',
            f'research_meta 包含不支持的字段：{", ".join(unknown)}',
        )

    out: dict[str, Any] = {}
    for sk, limit in _RESEARCH_META_STR_LIMITS.items():
        val = raw.get(sk)
        if val is None:
            out[sk] = None
        elif isinstance(val, str):
            trimmed = val.strip()
            if len(trimmed) > limit:
                raise EnterpriseServiceError(422, 'invalid_field', f'{sk} 长度不能超过 {limit} 字符')
            out[sk] = trimmed or None
        else:
            raise EnterpriseServiceError(422, 'invalid_field', f'{sk} 必须是字符串')

    region_map = dict_svc.get_region_map(session)
    for lk in _RESEARCH_META_LIST_KEYS:
        val = raw.get(lk)
        if val is None:
            out[lk] = []
            continue
        if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
            raise EnterpriseServiceError(422, 'invalid_field', f'{lk} 必须是字符串列表')
        seen: set[str] = set()
        cleaned_items: list[str] = []
        for item in val:
            t = item.strip()
            if not t:
                continue
            if lk == 'secondary_regions':
                if t not in region_map and not _REGION_CODE_6_RE.match(t):
                    raise EnterpriseServiceError(422, 'invalid_region_code', f'协同地区编码不合法：{t}')
            elif len(t) > 128:
                raise EnterpriseServiceError(422, 'invalid_field', f'{lk} 单项长度不能超过 128 字符')
            if t not in seen:
                seen.add(t)
                cleaned_items.append(t)
        out[lk] = cleaned_items

    return out


def _validate_region_and_industry(
    session: Session,
    region_code: Optional[str],
    industry_code: Optional[str],
    *,
    required: bool = False,
) -> tuple[Optional[str], Optional[str]]:
    region_map = dict_svc.get_region_map(session)
    industry_map = dict_svc.get_industry_map(session, selectable_only=True)

    clean_region = region_code.strip() if isinstance(region_code, str) and region_code.strip() else None
    clean_industry = industry_code.strip() if isinstance(industry_code, str) and industry_code.strip() else None

    if required and not clean_region:
        raise EnterpriseServiceError(422, 'required_field_missing', '确认画像时必须选择地区')
    if required and not clean_industry:
        raise EnterpriseServiceError(422, 'required_field_missing', '确认画像时必须选择行业')

    if clean_region is not None and clean_region not in region_map:
        raise EnterpriseServiceError(422, 'invalid_region_code', '地区编码不在受控字典范围内')
    if clean_industry is not None and clean_industry not in industry_map:
        raise EnterpriseServiceError(422, 'invalid_industry_code', '行业编码不在可选标准字典范围内')

    return clean_region, clean_industry


def _validate_scale(raw: Any) -> Optional[str]:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if not isinstance(raw, str):
        raise EnterpriseServiceError(422, 'invalid_scale', '企业规模必须是字符串')
    normalized = dict_svc.normalize_scale(raw)
    if not normalized:
        raise EnterpriseServiceError(422, 'invalid_scale', '企业规模不在受控字典范围内')
    return normalized


def _validate_attr_hints(raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise EnterpriseServiceError(422, 'invalid_attributes', 'attributes 必须是对象')
    out: dict[str, str] = {}
    for k, v in raw.items():
        if k not in _ALLOWED_ATTRIBUTE_KEYS:
            raise EnterpriseServiceError(422, 'field_not_allowed', f'不支持的属性键：{k}')
        if v not in _ALLOWED_ATTRIBUTE_STATES:
            raise EnterpriseServiceError(422, 'invalid_attribute_state', f'属性状态仅支持 KNOWN / UNKNOWN / NOT_APPLICABLE')
        out[k] = v
    return out


def serialize_enterprise(
    ent: Enterprise,
    profile: Optional[EnterpriseProfile],
    region_map: dict[str, str],
    industry_map: dict[str, str],
) -> dict[str, Any]:
    """序列化企业档案与 1:1 画像（不暴露内部租户或未采集敏感字段）。"""
    region_code = (profile.region_code if profile else None) or ent.region_code
    industry_code = (profile.industry_code if profile else None) or ent.industry_code
    policy_types = list((profile.policy_types if profile and isinstance(profile.policy_types, list) else []) or [])
    keywords = list((profile.keywords if profile and isinstance(profile.keywords, list) else []) or [])
    qualifications = list((profile.qualifications if profile and isinstance(profile.qualifications, list) else []) or [])
    scale = profile.scale if profile else None
    stored_attrs = profile.attributes if (profile and isinstance(profile.attributes, dict)) else {}
    attr_status = dict_svc.build_attribute_status(
        region_code=region_code,
        industry_code=industry_code,
        scale=scale,
        policy_types=policy_types,
        qualifications=qualifications,
        keywords=keywords,
        existing=stored_attrs,
    )
    provenance = dict(profile.provenance) if (profile and isinstance(profile.provenance, dict)) else {}
    research_meta = dict(profile.research_meta) if (profile and isinstance(profile.research_meta, dict)) else None

    return {
        'id': ent.id,
        'name': ent.name,
        'subject_type': (ent.subject_type or 'enterprise'),
        'region_code': region_code,
        'region_name': region_map.get(region_code) if region_code else None,
        'industry_code': industry_code,
        'industry_name': industry_map.get(industry_code) if industry_code else None,
        'scale': scale,
        'policy_types': policy_types,
        'keywords': keywords,
        'qualifications': qualifications,
        'research_meta': research_meta,
        'attributes': attr_status,
        'attribute_status': attr_status,
        'provenance': provenance,
        'profile_status': ent.profile_status or 'draft',
        'is_active': bool(ent.is_active),
        'archived_at': ent.archived_at.isoformat() if ent.archived_at else None,
        'confirmed_at': profile.confirmed_at.isoformat() if (profile and profile.confirmed_at) else None,
        'created_at': ent.created_at.isoformat() if ent.created_at else None,
        'updated_at': ent.updated_at.isoformat() if ent.updated_at else None,
    }


def _count_unarchived(session: Session, tenant_id: int) -> int:
    return int(
        session.query(func.count(Enterprise.id))
        .filter(Enterprise.tenant_id == tenant_id, Enterprise.archived_at.is_(None))
        .scalar()
        or 0
    )


def count_enterprise_quota(session: Session, tenant_id: int) -> tuple[int, int]:
    """返回 (未归档数, 已归档数)；当前不设单租户企业数量硬上限。"""
    tid = _require_tenant_id(tenant_id)
    used = _count_unarchived(session, tid)
    archived = int(
        session.query(func.count(Enterprise.id))
        .filter(Enterprise.tenant_id == tid, Enterprise.archived_at.is_not(None))
        .scalar()
        or 0
    )
    return used, archived


def list_enterprises(
    session: Session,
    tenant_id: int,
    *,
    include_archived: bool = False,
) -> list[dict[str, Any]]:
    tid = _require_tenant_id(tenant_id)
    query = session.query(Enterprise).filter(Enterprise.tenant_id == tid)
    if not include_archived:
        query = query.filter(Enterprise.archived_at.is_(None))
    rows = query.order_by(Enterprise.is_active.desc(), Enterprise.updated_at.desc(), Enterprise.id.desc()).all()
    if not rows:
        return []
    ent_ids = [row.id for row in rows]
    profiles = {
        prof.enterprise_id: prof
        for prof in session.query(EnterpriseProfile)
        .filter(
            EnterpriseProfile.tenant_id == tid,
            EnterpriseProfile.enterprise_id.in_(ent_ids),
        )
        .all()
    }
    region_map = dict_svc.get_region_map(session)
    industry_map = dict_svc.get_industry_map(session, selectable_only=True)
    return [serialize_enterprise(row, profiles.get(row.id), region_map, industry_map) for row in rows]


def get_enterprise(session: Session, tenant_id: int, enterprise_id: int) -> Optional[dict[str, Any]]:
    tid = _require_tenant_id(tenant_id)
    ent = (
        session.query(Enterprise)
        .filter(Enterprise.tenant_id == tid, Enterprise.id == int(enterprise_id))
        .first()
    )
    if ent is None:
        return None
    prof = (
        session.query(EnterpriseProfile)
        .filter(EnterpriseProfile.tenant_id == tid, EnterpriseProfile.enterprise_id == ent.id)
        .first()
    )
    region_map = dict_svc.get_region_map(session)
    industry_map = dict_svc.get_industry_map(session, selectable_only=True)
    return serialize_enterprise(ent, prof, region_map, industry_map)


def create_enterprise(
    session: Session,
    tenant_id: int,
    payload: dict[str, Any],
    actor: dict,
) -> dict[str, Any]:
    tid = _require_tenant_id(tenant_id)
    clean_payload = validate_raw_payload(payload, allowed_keys=_ALLOWED_ENTERPRISE_CREATE_KEYS)
    name = _validate_clean_name(clean_payload.get('name'))
    subject_type = _validate_subject_type(clean_payload.get('subject_type'))
    region_code, industry_code = _validate_region_and_industry(
        session, clean_payload.get('region_code'), clean_payload.get('industry_code'), required=False,
    )
    scale = _validate_scale(clean_payload.get('scale'))
    policy_types = _ensure_str_list(clean_payload.get('policy_types'), '政策类型')
    keywords = _ensure_str_list(clean_payload.get('keywords'), '关键词')
    qualifications = _ensure_str_list(clean_payload.get('qualifications'), '已有资质')
    research_meta = _validate_research_meta(session, clean_payload.get('research_meta'))
    attr_hints = _validate_attr_hints(clean_payload.get('attributes'))

    _lock_tenant(session, tid)

    dup = (
        session.query(Enterprise)
        .filter(Enterprise.tenant_id == tid, Enterprise.name == name)
        .first()
    )
    if dup is not None:
        raise EnterpriseServiceError(409, 'enterprise_name_exists', '当前租户下已存在同名企业档案')

    attr_status = dict_svc.build_attribute_status(
        region_code=region_code,
        industry_code=industry_code,
        scale=scale,
        policy_types=policy_types,
        qualifications=qualifications,
        keywords=keywords,
        existing=attr_hints,
    )
    now = datetime.now()
    ent = Enterprise(
        tenant_id=tid,
        name=name,
        subject_type=subject_type,
        region_code=region_code,
        industry_code=industry_code,
        profile_status='draft',
        is_active=False,
        archived_at=None,
        created_by=str((actor or {}).get('sub') or ''),
        created_at=now,
        updated_at=now,
    )
    session.add(ent)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise EnterpriseServiceError(409, 'enterprise_name_exists', '当前租户下已存在同名企业档案') from exc

    prof = EnterpriseProfile(
        tenant_id=tid,
        enterprise_id=ent.id,
        region_code=region_code,
        industry_code=industry_code,
        scale=scale,
        policy_types=policy_types,
        qualifications=qualifications,
        keywords=keywords,
        research_meta=research_meta,
        attributes=attr_status,
        provenance={'source': 'manual'},
        confirmed_at=None,
        updated_at=now,
    )
    session.add(prof)
    _write_audit(
        session,
        tenant_id=tid,
        actor=actor,
        action='enterprise_create',
        target=f'enterprise:{ent.id}',
        detail={'name': name, 'region_code': region_code, 'industry_code': industry_code},
    )
    session.flush()

    region_map = dict_svc.get_region_map(session)
    industry_map = dict_svc.get_industry_map(session, selectable_only=True)
    return serialize_enterprise(ent, prof, region_map, industry_map)


def update_enterprise(
    session: Session,
    tenant_id: int,
    enterprise_id: int,
    payload: dict[str, Any],
    actor: dict,
) -> dict[str, Any]:
    tid = _require_tenant_id(tenant_id)
    clean_payload = validate_raw_payload(payload, allowed_keys=_ALLOWED_ENTERPRISE_UPDATE_KEYS)

    ent = (
        session.query(Enterprise)
        .filter(Enterprise.tenant_id == tid, Enterprise.id == int(enterprise_id))
        .first()
    )
    if ent is None:
        raise EnterpriseServiceError(404, 'enterprise_not_found', '企业档案不存在')
    if ent.archived_at is not None:
        raise EnterpriseServiceError(409, 'enterprise_archived', '已归档企业不可修改，请新建档案')

    prof = (
        session.query(EnterpriseProfile)
        .filter(EnterpriseProfile.tenant_id == tid, EnterpriseProfile.enterprise_id == ent.id)
        .first()
    )
    if prof is None:
        prof = EnterpriseProfile(
            tenant_id=tid,
            enterprise_id=ent.id,
            region_code=ent.region_code,
            industry_code=ent.industry_code,
            policy_types=[],
            qualifications=[],
            keywords=[],
            attributes={},
            provenance={'source': 'manual'},
        )
        session.add(prof)
        session.flush()

    changed_fields: list[str] = []
    profile_changed = False

    if 'name' in clean_payload and clean_payload['name'] is not None:
        new_name = _validate_clean_name(clean_payload['name'])
        if new_name != ent.name:
            dup = (
                session.query(Enterprise)
                .filter(Enterprise.tenant_id == tid, Enterprise.name == new_name, Enterprise.id != ent.id)
                .first()
            )
            if dup is not None:
                raise EnterpriseServiceError(409, 'enterprise_name_exists', '当前租户下已存在同名企业档案')
            ent.name = new_name
            changed_fields.append('name')

    region_val = clean_payload['region_code'] if 'region_code' in clean_payload else prof.region_code
    industry_val = clean_payload['industry_code'] if 'industry_code' in clean_payload else prof.industry_code
    if 'region_code' in clean_payload or 'industry_code' in clean_payload:
        clean_region, clean_industry = _validate_region_and_industry(
            session, region_val, industry_val, required=False,
        )
        if 'region_code' in clean_payload and clean_region != prof.region_code:
            ent.region_code = clean_region
            prof.region_code = clean_region
            changed_fields.append('region_code')
            profile_changed = True
        if 'industry_code' in clean_payload and clean_industry != prof.industry_code:
            ent.industry_code = clean_industry
            prof.industry_code = clean_industry
            changed_fields.append('industry_code')
            profile_changed = True

    if 'scale' in clean_payload:
        new_scale = _validate_scale(clean_payload['scale'])
        if new_scale != prof.scale:
            prof.scale = new_scale
            changed_fields.append('scale')
            profile_changed = True

    if 'policy_types' in clean_payload:
        new_pt = _ensure_str_list(clean_payload['policy_types'], '政策类型')
        if new_pt != (prof.policy_types or []):
            prof.policy_types = new_pt
            changed_fields.append('policy_types')
            profile_changed = True

    if 'keywords' in clean_payload:
        new_kw = _ensure_str_list(clean_payload['keywords'], '关键词')
        if new_kw != (prof.keywords or []):
            prof.keywords = new_kw
            changed_fields.append('keywords')
            profile_changed = True

    if 'subject_type' in clean_payload:
        new_st = _validate_subject_type(clean_payload.get('subject_type'), default=(ent.subject_type or 'enterprise'))
        if new_st != (ent.subject_type or 'enterprise'):
            ent.subject_type = new_st
            changed_fields.append('subject_type')
            profile_changed = True

    if 'qualifications' in clean_payload:
        new_qual = _ensure_str_list(clean_payload['qualifications'], '已有资质')
        if new_qual != (prof.qualifications or []):
            prof.qualifications = new_qual
            changed_fields.append('qualifications')
            profile_changed = True

    if 'research_meta' in clean_payload:
        new_rm = _validate_research_meta(session, clean_payload.get('research_meta'))
        if new_rm != prof.research_meta:
            prof.research_meta = new_rm
            changed_fields.append('research_meta')
            profile_changed = True

    attr_hints = _validate_attr_hints(clean_payload.get('attributes')) if 'attributes' in clean_payload else (
        prof.attributes if isinstance(prof.attributes, dict) else {}
    )
    prof.attributes = dict_svc.build_attribute_status(
        region_code=prof.region_code,
        industry_code=prof.industry_code,
        scale=prof.scale,
        policy_types=list(prof.policy_types or []),
        qualifications=list(prof.qualifications or []),
        keywords=list(prof.keywords or []),
        existing=attr_hints,
    )

    if profile_changed:
        # 实质性修改匹配字段后需重新人工确认，防止未确认变更进入 C4 匹配
        ent.profile_status = 'draft'
        prof.confirmed_at = None

    now = datetime.now()
    ent.updated_at = now
    prof.updated_at = now
    _write_audit(
        session,
        tenant_id=tid,
        actor=actor,
        action='enterprise_update',
        target=f'enterprise:{ent.id}',
        detail={'changed_fields': changed_fields},
    )
    session.flush()

    region_map = dict_svc.get_region_map(session)
    industry_map = dict_svc.get_industry_map(session, selectable_only=True)
    return serialize_enterprise(ent, prof, region_map, industry_map)


def activate_enterprise(
    session: Session,
    tenant_id: int,
    enterprise_id: int,
    actor: dict,
) -> dict[str, Any]:
    tid = _require_tenant_id(tenant_id)
    _lock_tenant(session, tid)

    ent = (
        session.query(Enterprise)
        .filter(Enterprise.tenant_id == tid, Enterprise.id == int(enterprise_id))
        .first()
    )
    if ent is None:
        raise EnterpriseServiceError(404, 'enterprise_not_found', '企业档案不存在')
    if ent.archived_at is not None:
        raise EnterpriseServiceError(409, 'enterprise_archived', '已归档企业不可激活，请新建档案')

    previous_active_ids = [
        row.id
        for row in session.query(Enterprise)
        .filter(
            Enterprise.tenant_id == tid,
            Enterprise.is_active.is_(True),
            Enterprise.id != ent.id,
        )
        .all()
    ]
    if previous_active_ids:
        session.query(Enterprise).filter(
            Enterprise.tenant_id == tid,
            Enterprise.id.in_(previous_active_ids),
        ).update({Enterprise.is_active: False, Enterprise.updated_at: datetime.now()}, synchronize_session='fetch')
        session.flush()  # 先释放部分唯一索引，再激活目标企业

    ent.is_active = True
    ent.updated_at = datetime.now()
    _write_audit(
        session,
        tenant_id=tid,
        actor=actor,
        action='enterprise_activate',
        target=f'enterprise:{ent.id}',
        detail={'enterprise_id': ent.id, 'previous_active_ids': previous_active_ids},
    )
    session.flush()

    prof = (
        session.query(EnterpriseProfile)
        .filter(EnterpriseProfile.tenant_id == tid, EnterpriseProfile.enterprise_id == ent.id)
        .first()
    )
    region_map = dict_svc.get_region_map(session)
    industry_map = dict_svc.get_industry_map(session, selectable_only=True)
    return serialize_enterprise(ent, prof, region_map, industry_map)


def archive_enterprise(
    session: Session,
    tenant_id: int,
    enterprise_id: int,
    actor: dict,
) -> dict[str, Any]:
    tid = _require_tenant_id(tenant_id)
    _lock_tenant(session, tid)

    ent = (
        session.query(Enterprise)
        .filter(Enterprise.tenant_id == tid, Enterprise.id == int(enterprise_id))
        .first()
    )
    if ent is None:
        raise EnterpriseServiceError(404, 'enterprise_not_found', '企业档案不存在')

    already_archived = ent.archived_at is not None
    if not already_archived:
        ent.archived_at = datetime.now()
    was_active = bool(ent.is_active)
    ent.is_active = False
    ent.updated_at = datetime.now()

    _write_audit(
        session,
        tenant_id=tid,
        actor=actor,
        action='enterprise_archive',
        target=f'enterprise:{ent.id}',
        detail={'enterprise_id': ent.id, 'was_active': was_active, 'already_archived': already_archived},
    )
    session.flush()

    prof = (
        session.query(EnterpriseProfile)
        .filter(EnterpriseProfile.tenant_id == tid, EnterpriseProfile.enterprise_id == ent.id)
        .first()
    )
    region_map = dict_svc.get_region_map(session)
    industry_map = dict_svc.get_industry_map(session, selectable_only=True)
    return serialize_enterprise(ent, prof, region_map, industry_map)


def lookup_enterprise(
    session: Session,
    tenant_id: int,
    name: str,
    intro: Optional[str] = None,
) -> dict[str, Any]:
    """确定性字典兜底入口（零 LLM 调用，不落库）。"""
    _require_tenant_id(tenant_id)
    clean_name = _validate_clean_name(name)
    clean_intro = (intro or '').strip() if isinstance(intro, str) else ''

    matched = dict_svc.lookup_from_dictionary(session, clean_name, clean_intro or None)
    return {
        'draft': matched['draft'],
        'attribute_status': matched['attribute_status'],
        'mode': 'dictionary',
        'fallback_reason': None,
        'provenance': matched['provenance'],
        'needs_confirmation': True,
    }


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ValueError('empty_response')
    cleaned = raw_text.strip()
    fence_match = _JSON_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError('non_object_json')
    return parsed


def _invoke_llm_with_timeout_raw(gateway: Any, messages: list[dict[str, str]]) -> tuple[str, Any]:
    def _call() -> Any:
        try:
            return gateway.chat(
                messages,
                model_tier='flash',
                max_tokens=600,
                reasoning_effort='low',
                temperature=0.0,
            )
        except TypeError:
            return gateway.chat(messages)

    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(_call)
    try:
        resp = future.result(timeout=LLM_INTAKE_TIMEOUT_SECONDS)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    if hasattr(resp, 'content'):
        return str(resp.content or ''), resp
    if isinstance(resp, dict):
        return str(resp.get('content') or ''), resp
    return str(resp or ''), resp


def _invoke_llm_with_timeout(gateway: Any, messages: list[dict[str, str]]) -> str:
    text, _ = _invoke_llm_with_timeout_raw(gateway, messages)
    return text


def _resolve_intake_gateway(gateway: Any = None) -> tuple[Any, str, Optional[str]]:
    """返回 (client|None, fallback_mode, fallback_reason)。"""
    if gateway is not None:
        return gateway, 'dictionary', None
    try:
        client = llm_gateway.get_llm_client()
        return client, 'llm', None
    except RuntimeError as exc:
        msg = str(exc or '')
        if 'PRIVATE_API_KEY' in msg or '未配置环境变量' in msg:
            return None, 'dictionary', None
        return None, 'dictionary_fallback', 'strict_inner_policy_blocked'
    except Exception as exc:
        return None, 'dictionary_fallback', f'gateway_init_error:{type(exc).__name__}'


def _merge_str_lists(*groups: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for group in groups:
        for item in group or []:
            if item and item not in seen:
                seen.add(item)
                out.append(item)
    return out


def _lookup_existing_enterprise_draft(
    session: Session,
    tenant_id: int,
    clean_name: str,
) -> Optional[dict[str, Any]]:
    """优先命中本租户未归档同名企业（严格按 tenant_id 隔离）。"""
    ent = (
        session.query(Enterprise)
        .filter(
            Enterprise.tenant_id == tenant_id,
            Enterprise.name == clean_name,
            Enterprise.archived_at.is_(None),
        )
        .first()
    )
    if ent is None:
        return None
    prof = (
        session.query(EnterpriseProfile)
        .filter(
            EnterpriseProfile.tenant_id == tenant_id,
            EnterpriseProfile.enterprise_id == ent.id,
        )
        .first()
    )
    region_map = dict_svc.get_region_map(session)
    industry_map = dict_svc.get_industry_map(session, selectable_only=True)
    region_code = (prof.region_code if prof else None) or ent.region_code
    industry_code = (prof.industry_code if prof else None) or ent.industry_code
    scale = prof.scale if prof else None
    policy_types = list((prof.policy_types if prof and isinstance(prof.policy_types, list) else []) or [])
    qualifications = list((prof.qualifications if prof and isinstance(prof.qualifications, list) else []) or [])
    keywords = list((prof.keywords if prof and isinstance(prof.keywords, list) else []) or [])
    existing_attrs = prof.attributes if (prof and isinstance(prof.attributes, dict)) else {}

    attr_status = dict_svc.build_attribute_status(
        region_code=region_code,
        industry_code=industry_code,
        scale=scale,
        policy_types=policy_types,
        qualifications=qualifications,
        keywords=keywords,
        existing=existing_attrs,
    )
    return {
        'draft': {
            'name': ent.name,
            'region_code': region_code,
            'region_name': region_map.get(region_code) if region_code else None,
            'industry_code': industry_code,
            'industry_name': industry_map.get(industry_code) if industry_code else None,
            'scale': scale,
            'policy_types': policy_types,
            'qualifications': qualifications,
            'keywords': keywords,
        },
        'attribute_status': attr_status,
        'mode': 'dictionary',
        'fallback_reason': None,
        'provenance': {
            'source': 'tenant_enterprise',
            'enterprise_matched': True,
            'matched_fields': ['tenant_enterprise'],
        },
        'needs_confirmation': True,
    }


def _lookup_base_for_intake(
    session: Session,
    tenant_id: int,
    clean_name: str,
) -> tuple[dict[str, Any], bool]:
    """返回 (基础草稿, 是否命中租户档案或预置企业卡)；不解析 intro 以免误覆盖 LLM 抽取。"""
    existing = _lookup_existing_enterprise_draft(session, tenant_id, clean_name)
    if existing is not None:
        return existing, True
    matched = dict_svc.lookup_from_dictionary(session, clean_name, None)
    base_result = {
        'draft': matched['draft'],
        'attribute_status': matched['attribute_status'],
        'mode': 'dictionary',
        'fallback_reason': None,
        'provenance': matched['provenance'],
        'needs_confirmation': True,
    }
    return base_result, bool(matched['provenance'].get('demo_card_matched'))


def _build_fallback_draft(
    session: Session,
    tenant_id: int,
    base_result: dict[str, Any],
    base_hit: bool,
    clean_name: str,
    clean_intro: str,
    *,
    mode: str,
    fallback_reason: Optional[str],
) -> dict[str, Any]:
    """字典/回落草稿构造：若命中本租户已有档案，保留其确定字段并合并 intro 命中项。"""
    result = lookup_enterprise(session, tenant_id, clean_name, clean_intro or None)
    if base_hit and base_result['provenance'].get('source') == 'tenant_enterprise':
        b_draft = base_result['draft']
        i_draft = result['draft']
        region_map = dict_svc.get_region_map(session)
        industry_map = dict_svc.get_industry_map(session, selectable_only=True)
        merged_region = b_draft['region_code'] or i_draft['region_code']
        merged_industry = b_draft['industry_code'] or i_draft['industry_code']
        merged_scale = b_draft['scale'] or i_draft['scale']
        merged_pt = _merge_str_lists(b_draft['policy_types'], i_draft['policy_types'])
        merged_qual = _merge_str_lists(b_draft['qualifications'], i_draft['qualifications'])
        merged_kw = _merge_str_lists(b_draft['keywords'], i_draft['keywords'])
        result = {
            'draft': {
                'name': clean_name,
                'region_code': merged_region,
                'region_name': region_map.get(merged_region) if merged_region else None,
                'industry_code': merged_industry,
                'industry_name': industry_map.get(merged_industry) if merged_industry else None,
                'scale': merged_scale,
                'policy_types': merged_pt,
                'qualifications': merged_qual,
                'keywords': merged_kw,
            },
            'attribute_status': dict_svc.build_attribute_status(
                region_code=merged_region,
                industry_code=merged_industry,
                scale=merged_scale,
                policy_types=merged_pt,
                qualifications=merged_qual,
                keywords=merged_kw,
                existing=base_result['attribute_status'],
            ),
            'mode': mode,
            'fallback_reason': fallback_reason,
            'provenance': dict(base_result['provenance']),
            'needs_confirmation': True,
        }
    else:
        result['mode'] = mode
        result['fallback_reason'] = fallback_reason
    return result


def smart_intake(
    session: Session,
    tenant_id: int,
    name: str,
    intro: Optional[str] = None,
    gateway: Any = None,
    *,
    actor: Optional[dict] = None,
) -> dict[str, Any]:
    """双轨智能建档（只返回草稿，绝不写入 enterprises / enterprise_profiles）。

    优先级：
    1) 本租户未归档档案 / 预置企业卡命中且无额外 intro 时，直接返回草稿（零模型调用）；
    2) 未命中或补充了 intro 时，若有可用内网模型则结构化抽取并合并补全（不覆盖已确定映射）；
    3) 无 Key 时返回 mode='dictionary'；内网锁拦截/超时/非法 JSON/敏感输出时回落 mode='dictionary_fallback'。
    """
    tid = _require_tenant_id(tenant_id)
    clean_name = _validate_clean_name(name)
    clean_intro = ''
    if intro is not None:
        if not isinstance(intro, str):
            raise EnterpriseServiceError(422, 'invalid_intro', '企业简介必须是字符串')
        clean_intro = intro.strip()

    base_result, base_hit = _lookup_base_for_intake(session, tid, clean_name)
    if base_hit and not clean_intro:
        if actor is not None:
            _write_audit(
                session,
                tenant_id=tid,
                actor=actor,
                action='enterprise_smart_intake',
                target='enterprise:draft',
                detail={
                    'name': clean_name,
                    'mode': 'dictionary',
                    'fallback_reason': None,
                    'base_source': base_result['provenance'].get('source'),
                },
            )
        return base_result

    client, mode_hint, init_reason = _resolve_intake_gateway(gateway)
    if client is None:
        result = _build_fallback_draft(
            session,
            tid,
            base_result,
            base_hit,
            clean_name,
            clean_intro,
            mode=mode_hint,
            fallback_reason=init_reason,
        )
        if actor is not None:
            _write_audit(
                session,
                tenant_id=tid,
                actor=actor,
                action='enterprise_smart_intake',
                target='enterprise:draft',
                detail={'name': clean_name, 'mode': mode_hint, 'fallback_reason': init_reason},
            )
        return result

    sanitized_intro, _ = sanitize_text(clean_intro, mask_contacts=True)
    llm_intro = sanitized_intro[:LLM_INTRO_BUDGET_CHARS]
    region_map = dict_svc.get_region_map(session)
    industry_map = dict_svc.get_industry_map(session, selectable_only=True)

    system_prompt = (
        '你是企业轻量画像结构化抽取助手。仅根据输入的企业名称和公开简介抽取以下 JSON 字段，'
        '不要猜测或编造未提及的信息，严禁输出财务、人员明细、社保、审计、证件、附件等敏感字段。'
        '只返回合法 JSON 对象，字段仅限：region_code, industry_code, scale, policy_types, '
        'keywords, qualifications, attribute_status, provenance。'
        f'可选 region_code：{json.dumps(region_map, ensure_ascii=False)}；'
        f'可选 industry_code：{json.dumps(industry_map, ensure_ascii=False)}；'
        f'可选 scale：{list(dict_svc.ALLOWED_SCALES)}；'
        f'可选 policy_types：{list(dict_svc.ALLOWED_POLICY_TYPES)}；'
        f'可选 qualifications：{list(dict_svc.ALLOWED_QUALIFICATIONS)}；'
        f'可选 keywords：{list(dict_svc.ALLOWED_KEYWORDS)}。'
        '未提及或不在选项内的编码请置 null 或 []。'
    )
    user_prompt = json.dumps({'name': clean_name, 'intro': llm_intro}, ensure_ascii=False)

    fallback_reason: Optional[str] = None
    hook_attached = attach_llm_usage_hook(
        client,
        session,
        tenant_id=tid,
        user_id=(actor or {}).get('uid'),
        module='enterprise_intake',
        target_id=None,
    )
    try:
        raw_content, raw_resp = _invoke_llm_with_timeout_raw(
            client,
            [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': user_prompt},
            ],
        )
        if not hook_attached:
            models_dict = getattr(client, 'models', None)
            fb_model = (
                str(models_dict.get('flash') or models_dict.get('flagship') or '')
                if isinstance(models_dict, dict)
                else None
            )
            record_usage_fallback(
                session,
                raw_resp,
                tenant_id=tid,
                user_id=(actor or {}).get('uid'),
                module='enterprise_intake',
                target_id=None,
                model_name=fb_model,
                call_type='chat',
            )
        parsed = _extract_json_object(raw_content)

        err_code, _ = _find_forbidden_keys(parsed)
        if err_code:
            fallback_reason = 'sensitive_output_rejected'
            raise ValueError(fallback_reason)

        raw_region = parsed.get('region_code')
        llm_region = str(raw_region).strip() if isinstance(raw_region, str) and str(raw_region).strip() in region_map else None

        raw_industry = parsed.get('industry_code')
        llm_industry = str(raw_industry).strip() if isinstance(raw_industry, str) and str(raw_industry).strip() in industry_map else None

        llm_scale = dict_svc.normalize_scale(parsed.get('scale'))
        llm_policy_types = dict_svc.normalize_policy_types(
            parsed.get('policy_types') if isinstance(parsed.get('policy_types'), list) else None
        )
        llm_qualifications = dict_svc.normalize_qualifications(
            parsed.get('qualifications') if isinstance(parsed.get('qualifications'), list) else None
        )
        llm_keywords = dict_svc.normalize_keywords(
            parsed.get('keywords') if isinstance(parsed.get('keywords'), list) else None
        )

        # 合并策略：保留已确定的字典/租户档案映射，仅用 LLM 结果补全空缺与增量标签
        base_draft = base_result['draft']
        region_code = base_draft['region_code'] or llm_region
        industry_code = base_draft['industry_code'] or llm_industry
        scale = base_draft['scale'] or llm_scale
        policy_types = _merge_str_lists(base_draft['policy_types'], llm_policy_types)
        qualifications = _merge_str_lists(base_draft['qualifications'], llm_qualifications)
        keywords = _merge_str_lists(base_draft['keywords'], llm_keywords)

        raw_attr = parsed.get('attribute_status') if isinstance(parsed.get('attribute_status'), dict) else {}
        safe_attr_hints = {
            **base_result['attribute_status'],
            **{
                k: v for k, v in raw_attr.items()
                if k in _ALLOWED_ATTRIBUTE_KEYS and v in _ALLOWED_ATTRIBUTE_STATES
            },
        }
        attr_status = dict_svc.build_attribute_status(
            region_code=region_code,
            industry_code=industry_code,
            scale=scale,
            policy_types=policy_types,
            qualifications=qualifications,
            keywords=keywords,
            existing=safe_attr_hints,
        )
        result = {
            'draft': {
                'name': clean_name,
                'region_code': region_code,
                'region_name': region_map.get(region_code) if region_code else None,
                'industry_code': industry_code,
                'industry_name': industry_map.get(industry_code) if industry_code else None,
                'scale': scale,
                'policy_types': policy_types,
                'qualifications': qualifications,
                'keywords': keywords,
            },
            'attribute_status': attr_status,
            'mode': 'llm',
            'fallback_reason': None,
            'provenance': {
                'source': 'llm',
                'dictionary_verified': True,
                'base_merged': base_hit,
                'intro_sanitized': bool(sanitized_intro != clean_intro),
            },
            'needs_confirmation': True,
        }
    except FuturesTimeoutError:
        fallback_reason = 'llm_timeout'
        result = _build_fallback_draft(
            session, tid, base_result, base_hit, clean_name, clean_intro,
            mode='dictionary_fallback', fallback_reason=fallback_reason,
        )
    except (ValueError, json.JSONDecodeError) as exc:
        fallback_reason = fallback_reason or f'invalid_llm_output:{str(exc)[:64]}'
        result = _build_fallback_draft(
            session, tid, base_result, base_hit, clean_name, clean_intro,
            mode='dictionary_fallback', fallback_reason=fallback_reason,
        )
    except Exception as exc:
        fallback_reason = f'llm_error:{type(exc).__name__}'
        result = _build_fallback_draft(
            session, tid, base_result, base_hit, clean_name, clean_intro,
            mode='dictionary_fallback', fallback_reason=fallback_reason,
        )
    finally:
        if hook_attached and callable(getattr(client, 'set_usage_hook', None)):
            try:
                client.set_usage_hook(None)
            except Exception:
                pass

    if actor is not None:
        _write_audit(
            session,
            tenant_id=tid,
            actor=actor,
            action='enterprise_smart_intake',
            target='enterprise:draft',
            detail={'name': clean_name, 'mode': result['mode'], 'fallback_reason': result['fallback_reason']},
        )
    return result


def is_seed_demo_enabled() -> bool:
    raw = os.environ.get('SEED_DEMO_DATA', '1').strip().lower()
    return raw not in _SEED_DISABLED_VALUES


def ensure_demo_enterprise(session: Session, tenant_id: Optional[int] = None) -> dict[str, Any]:
    """幂等预置「北京双湃智安」企业与画像（受 SEED_DEMO_DATA=0 约束）。"""
    if not is_seed_demo_enabled():
        return {'skipped': True, 'reason': 'SEED_DEMO_DATA disabled'}

    if tenant_id is None:
        tenant = session.query(Tenant).filter(Tenant.code == 'policyguard').first()
        if tenant is None:
            raise RuntimeError('未找到 code=policyguard 租户，请先运行 init_db() 初始化基础租户')
        tid = int(tenant.id)
    else:
        tid = int(tenant_id)
        tenant = _lock_tenant(session, tid)

    _lock_tenant(session, tid)

    now = datetime.now()
    ent = (
        session.query(Enterprise)
        .filter(Enterprise.tenant_id == tid, Enterprise.name == dict_svc.DEMO_ENTERPRISE_NAME)
        .first()
    )
    created = False
    if ent is None:
        ent = Enterprise(
            tenant_id=tid,
            name=dict_svc.DEMO_ENTERPRISE_NAME,
            region_code='110000',
            industry_code='I65',
            profile_status='confirmed',
            is_active=False,
            archived_at=None,
            created_by='seed',
            created_at=now,
            updated_at=now,
        )
        session.add(ent)
        session.flush()
        created = True
    else:
        ent.region_code = '110000'
        ent.industry_code = 'I65'
        ent.profile_status = 'confirmed'
        ent.updated_at = now

    default_policy_types = list(dict_svc._DEMO_FACTS['policy_types'])  # type: ignore[arg-type]
    prof = (
        session.query(EnterpriseProfile)
        .filter(EnterpriseProfile.tenant_id == tid, EnterpriseProfile.enterprise_id == ent.id)
        .first()
    )
    if prof is None:
        effective_policy_types = list(default_policy_types)
        attr_status = dict_svc.build_attribute_status(
            region_code='110000',
            industry_code='I65',
            scale='中小企业',
            policy_types=effective_policy_types,
            qualifications=['高新技术企业', '科技型中小企业'],
            keywords=['网络安全', '数据安全', '人工智能'],
        )
        prof = EnterpriseProfile(
            tenant_id=tid,
            enterprise_id=ent.id,
            region_code='110000',
            industry_code='I65',
            scale='中小企业',
            policy_types=effective_policy_types,
            qualifications=['高新技术企业', '科技型中小企业'],
            keywords=['网络安全', '数据安全', '人工智能'],
            attributes=attr_status,
            provenance={'source': 'seed', 'source_note': 'C2 demo seed'},
            confirmed_at=now,
            updated_at=now,
        )
        session.add(prof)
    else:
        prof.region_code = '110000'
        prof.industry_code = 'I65'
        prof.scale = '中小企业'
        # 仅在原有 policy_types 为空（None / []）时补写默认偏好，绝不覆盖用户手动修改
        if not prof.policy_types:
            prof.policy_types = list(default_policy_types)
        effective_policy_types = list(prof.policy_types)
        attr_status = dict_svc.build_attribute_status(
            region_code='110000',
            industry_code='I65',
            scale='中小企业',
            policy_types=effective_policy_types,
            qualifications=['高新技术企业', '科技型中小企业'],
            keywords=['网络安全', '数据安全', '人工智能'],
        )
        prof.qualifications = ['高新技术企业', '科技型中小企业']
        prof.keywords = ['网络安全', '数据安全', '人工智能']
        prof.attributes = attr_status
        prof.provenance = {'source': 'seed', 'source_note': 'C2 demo seed'}
        if prof.confirmed_at is None:
            prof.confirmed_at = now
        prof.updated_at = now

    # 仅当本租户尚无激活企业且双湃未归档时设为激活，绝不抢占用户已激活企业
    has_other_active = (
        session.query(Enterprise.id)
        .filter(
            Enterprise.tenant_id == tid,
            Enterprise.is_active.is_(True),
            Enterprise.archived_at.is_(None),
        )
        .first()
        is not None
    )
    if not has_other_active and ent.archived_at is None:
        ent.is_active = True

    _write_audit(
        session,
        tenant_id=tid,
        actor={'sub': 'seed', 'role': 'system'},
        action='seed_demo_enterprise',
        target=f'enterprise:{ent.id}',
        detail={'name': ent.name, 'created': created, 'is_active': bool(ent.is_active)},
    )
    session.flush()
    return {
        'skipped': False,
        'created': created,
        'enterprise_id': ent.id,
        'name': ent.name,
        'is_active': bool(ent.is_active),
    }


def ensure_demo_research_team(session: Session, tenant_id: Optional[int] = None) -> dict[str, Any]:
    """独立幂等预置「北京交通大学工业互联网安全研究中心」科研团队画像（受 SEED_DEMO_DATA=0 约束，绝不抢占激活态）。"""
    if not is_seed_demo_enabled():
        return {'skipped': True, 'reason': 'SEED_DEMO_DATA disabled'}

    if tenant_id is None:
        tenant = session.query(Tenant).filter(Tenant.code == 'policyguard').first()
        if tenant is None:
            raise RuntimeError('未找到 code=policyguard 租户，请先运行 init_db() 初始化基础租户')
        tid = int(tenant.id)
    else:
        tid = int(tenant_id)
        _lock_tenant(session, tid)

    _lock_tenant(session, tid)

    industry_map = dict_svc.get_industry_map(session, selectable_only=True)
    eff_industry = 'M73' if 'M73' in industry_map else 'I65'
    default_policy_types = ['研发创新', '科研项目', '财政补贴', '资质认定']
    default_keywords = ['工业互联网安全', '工控安全', '工业软件', '商用密码', '人工智能安全']
    default_research_meta: dict[str, Any] = {
        'institution': '北京交通大学工业互联网安全研究中心',
        'leader_name': '陶耀东',
        'leader_title': '教授 / 研究员',
        'research_fields': ['工业互联网安全', '工控安全', '工业软件', '商用密码', '人工智能安全'],
        'academic_roles': ['中国通信学会工业互联网安全专委会委员', '工业信息安全产业发展联盟专家'],
        'prior_projects': ['工信部工业互联网创新发展工程项目', '国家级重点研发计划工业控制系统安全专项'],
        'awards': ['省部级科学技术进步奖'],
        'collab_enterprises': ['北京双湃智安科技有限公司'],
        'secondary_regions': ['210000', '210100'],
    }

    now = datetime.now()
    ent = (
        session.query(Enterprise)
        .filter(Enterprise.tenant_id == tid, Enterprise.name == DEMO_RESEARCH_TEAM_NAME)
        .first()
    )
    created = False
    if ent is None:
        ent = Enterprise(
            tenant_id=tid,
            name=DEMO_RESEARCH_TEAM_NAME,
            subject_type='research_team',
            region_code='110000',
            industry_code=eff_industry,
            profile_status='confirmed',
            is_active=False,
            archived_at=None,
            created_by='seed',
            created_at=now,
            updated_at=now,
        )
        session.add(ent)
        session.flush()
        created = True
    else:
        ent.subject_type = 'research_team'
        ent.region_code = '110000'
        ent.industry_code = eff_industry
        ent.profile_status = 'confirmed'
        ent.updated_at = now

    prof = (
        session.query(EnterpriseProfile)
        .filter(EnterpriseProfile.tenant_id == tid, EnterpriseProfile.enterprise_id == ent.id)
        .first()
    )
    if prof is None:
        attr_status = dict_svc.build_attribute_status(
            region_code='110000',
            industry_code=eff_industry,
            scale=None,
            policy_types=default_policy_types,
            qualifications=[],
            keywords=default_keywords,
        )
        prof = EnterpriseProfile(
            tenant_id=tid,
            enterprise_id=ent.id,
            region_code='110000',
            industry_code=eff_industry,
            scale=None,
            policy_types=list(default_policy_types),
            qualifications=[],
            keywords=list(default_keywords),
            research_meta=dict(default_research_meta),
            attributes=attr_status,
            provenance={'source': 'seed', 'source_note': 'C9.17 demo research team seed'},
            confirmed_at=now,
            updated_at=now,
        )
        session.add(prof)
    else:
        prof.region_code = '110000'
        prof.industry_code = eff_industry
        if not prof.policy_types:
            prof.policy_types = list(default_policy_types)
        if not prof.keywords:
            prof.keywords = list(default_keywords)
        if not prof.research_meta:
            prof.research_meta = dict(default_research_meta)
        prof.attributes = dict_svc.build_attribute_status(
            region_code=prof.region_code,
            industry_code=prof.industry_code,
            scale=prof.scale,
            policy_types=list(prof.policy_types or []),
            qualifications=list(prof.qualifications or []),
            keywords=list(prof.keywords or []),
        )
        if prof.confirmed_at is None:
            prof.confirmed_at = now
        prof.updated_at = now

    # 绝不抢占已有激活企业/科研团队
    has_any_active = (
        session.query(Enterprise.id)
        .filter(
            Enterprise.tenant_id == tid,
            Enterprise.is_active.is_(True),
            Enterprise.archived_at.is_(None),
        )
        .first()
        is not None
    )
    if not has_any_active and ent.archived_at is None:
        ent.is_active = True

    _write_audit(
        session,
        tenant_id=tid,
        actor={'sub': 'seed', 'role': 'system'},
        action='seed_demo_research_team',
        target=f'enterprise:{ent.id}',
        detail={'name': ent.name, 'subject_type': 'research_team', 'created': created, 'is_active': bool(ent.is_active)},
    )
    session.flush()
    return {
        'skipped': False,
        'created': created,
        'enterprise_id': ent.id,
        'name': ent.name,
        'subject_type': 'research_team',
        'is_active': bool(ent.is_active),
    }
