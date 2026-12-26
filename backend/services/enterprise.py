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
from pathlib import Path
import re
import tempfile
from typing import Any, Mapping, Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.models import AuditLog, Enterprise, EnterpriseProfile, Tenant
from backend.services import dictionary as dict_svc
from backend.services.llm_usage import attach_llm_usage_hook, record_usage_fallback
from core import llm_gateway
from core.parser import parse_document
from core.privacy_sanitizer import sanitize_text
from core.source_guard import safe_fetch_public_url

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
_ALLOWED_SMART_INTAKE_KEYS = frozenset({'name', 'intro', 'source_url', 'subject_type'})
_INTAKE_ALLOWED_UPLOAD_EXTS = frozenset({'.pdf', '.docx', '.txt', '.md', '.png', '.jpg', '.jpeg'})
_INTAKE_MAX_UPLOAD_BYTES = 20 * 1024 * 1024

_BIRTHDATE_MASK_RE = re.compile(
    r'((?:出生日期|出生年月|生日|生于)\s*[：:=]?\s*)((?:19|20)\d{2}[年.\-/]\d{1,2}(?:[月.\-/]\d{1,2}日?)?)'
)
_ADDRESS_MASK_RE = re.compile(
    r'((?:家庭住址|个人住址|居住地址|户籍地址|现住址)\s*[：:=]\s*)([^\n\r；;，,]{2,60})'
)
_LABELED_ID_MASK_RE = re.compile(
    r'((?:身份证号?|居民身份证|证件号码)\s*[：:=]?\s*)([1-9]\d{16}[0-9Xx])'
)
_LABELED_BANK_MASK_RE = re.compile(
    r'((?:银行卡号?|银行账号|对公账号|卡号)\s*[：:=]?\s*)(\d[\d \-]{10,24}\d)'
)
_ENT_NAME_INFER_RE = re.compile(
    r'([\u4e00-\u9fff]{2,26}(?:股份有限公司|有限责任公司|科技有限公司|信息技术有限公司|安全科技有限公司|有限公司|集团))'
)
_RT_INST_INFER_RE = re.compile(
    r'([\u4e00-\u9fff]{2,18}(?:大学|学院|中国科学院|中国工程院)[\u4e00-\u9fff]{0,24}(?:研究中心|重点实验室|实验室|研究所|研究院|学院|课题组|团队))'
)
_RT_INST_FALLBACK_RE = re.compile(
    r'([\u4e00-\u9fff]{2,24}(?:研究中心|重点实验室|国家实验室|研究所|研究院|实验室))'
)
_LEADER_LABELED_RE = re.compile(
    r'(?:带头人|团队负责人|项目负责人|负责人|中心主任|实验室主任|主任|首席科学家|课题组长)\s*[：:]\s*([\u4e00-\u9fff]{2,4})'
)
_LEADER_TITLE_BEFORE_RE = re.compile(
    r'([\u4e00-\u9fff]{2,4})\s*[，,（(\s]*(?:教授|研究员|博士生导师|博导|副教授|副研究员)'
)
_TITLE_TOKENS: tuple[str, ...] = (
    '院士', '长江学者', '国家杰青', '教授', '研究员', '博士生导师', '副教授', '副研究员',
    '首席科学家', '院长', '副院长', '中心主任', '实验室主任', '主任',
)
_RESEARCH_FIELD_SECTION_RE = re.compile(
    r'(?:主要研究方向|核心研究方向|研究方向|研究领域|学科方向)\s*[：:]\s*([^\n\r。；;]{2,180})'
)
_ACADEMIC_ROLE_RE = re.compile(
    r'(?:学术任职|学术兼职|社会兼职|兼任|现任|担任)\s*[：:]?\s*([^\n\r。]{4,140})'
)
_PRIOR_PROJECT_RE = re.compile(
    r'(?:主持|承担|牵头|负责|参与)(?:了|完成|多项)?[^。\n\r]{0,16}'
    r'((?:国家自然科学基金|国家重点研发计划|国家科技重大专项|国家863|国家973|工信部|科技部|教育部|北京市|省部级)[^。\n\r；;，,]{2,60}(?:项目|课题|专项|工程|计划|基金))'
)
_AWARD_RE = re.compile(
    r'((?:国家|省部级|北京市|教育部|中国[\u4e00-\u9fff]{1,10}学会|行业学会)?'
    r'(?:科学技术进步奖|科技进步奖|技术发明奖|自然科学奖|科学技术奖|教学成果奖|科技奖)'
    r'(?:特等奖|一等奖|二等奖|三等奖)?)'
)
_COLLAB_SECTION_RE = re.compile(
    r'(?:产学研合作企业|产学研协同企业|协同企业|合作企业|联合申报单位|合作单位)\s*[：:]\s*([^\n\r。；;]{2,200})'
)
_PRIMARY_REGION_HINT_RE = re.compile(
    r'(?:所在地区|所在地|注册地|依托地区|位于|地处)\s*[：:]?\s*([^\n\r。；;]{2,40})'
)
_PAGE_TITLE_SUFFIX_RE = re.compile(
    r'[\s\-_|—]+(?:官方网站|官网|首页|关于我们|企业简介|公司简介|团队介绍|实验室简介|主页).*$'
)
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


def _invoke_llm_with_timeout_raw(
    gateway: Any,
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 600,
) -> tuple[str, Any]:
    def _call() -> Any:
        try:
            return gateway.chat(
                messages,
                model_tier='flash',
                max_tokens=max_tokens,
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


def _sanitize_intake_text(text: str) -> tuple[str, dict[str, int]]:
    """C9.19 · 智能建档全量 PII 脱敏（身份证/银行卡/手机/邮箱/出生日期/家庭住址）。"""
    if not text or not isinstance(text, str):
        return '', {
            'id_masked': 0,
            'bank_masked': 0,
            'phone_masked': 0,
            'email_masked': 0,
            'birth_masked': 0,
            'address_masked': 0,
        }

    step1, stats = sanitize_text(text, mask_contacts=True)
    extra_id = 0
    extra_bank = 0
    birth_masked = 0
    address_masked = 0

    def _mask_labeled_id(m: re.Match) -> str:
        nonlocal extra_id
        cand = m.group(2)
        if '*' in cand:
            return m.group(0)
        extra_id += 1
        return f"{m.group(1)}{cand[:3]}{'*' * 11}{cand[-4:]}"

    step2 = _LABELED_ID_MASK_RE.sub(_mask_labeled_id, step1)

    def _mask_labeled_bank(m: re.Match) -> str:
        nonlocal extra_bank
        cand = m.group(2)
        if '*' in cand:
            return m.group(0)
        digit_indices = [idx for idx, ch in enumerate(cand) if ch.isdigit()]
        if len(digit_indices) < 12 or len(digit_indices) > 25:
            return m.group(0)
        extra_bank += 1
        mask_pos = set(digit_indices[4:-4])
        masked = ''.join('*' if idx in mask_pos else ch for idx, ch in enumerate(cand))
        return f'{m.group(1)}{masked}'

    step3 = _LABELED_BANK_MASK_RE.sub(_mask_labeled_bank, step2)

    def _mask_birth(m: re.Match) -> str:
        nonlocal birth_masked
        birth_masked += 1
        return f'{m.group(1)}****-**-**'

    step4 = _BIRTHDATE_MASK_RE.sub(_mask_birth, step3)

    def _mask_addr(m: re.Match) -> str:
        nonlocal address_masked
        address_masked += 1
        return f'{m.group(1)}[已脱敏]'

    step5 = _ADDRESS_MASK_RE.sub(_mask_addr, step4)
    merged_stats = {
        'id_masked': int(stats.get('id_masked') or 0) + extra_id,
        'bank_masked': int(stats.get('bank_masked') or 0) + extra_bank,
        'phone_masked': int(stats.get('phone_masked') or 0),
        'email_masked': int(stats.get('email_masked') or 0),
        'birth_masked': birth_masked,
        'address_masked': address_masked,
    }
    return step5, merged_stats


def _validate_intake_file_magic(ext: str, raw_bytes: bytes) -> None:
    """校验公开简介上传文件的字节魔数，阻止伪装文件流入解析器。"""
    low = (ext or '').lower()
    head = raw_bytes[:1024]
    if low == '.pdf':
        if b'%PDF-' not in head:
            raise EnterpriseServiceError(
                422, 'invalid_file_magic', 'PDF 文件头校验失败，请确认上传的是有效的 PDF 文档',
            )
    elif low == '.docx':
        if not head.startswith(b'PK'):
            raise EnterpriseServiceError(
                422, 'invalid_file_magic', 'DOCX 文件头校验失败，请确认上传的是有效的 Word 文档',
            )
    elif low == '.png':
        if not head.startswith(b'\x89PNG\r\n\x1a\n'):
            raise EnterpriseServiceError(
                422, 'invalid_file_magic', 'PNG 图片文件头校验失败，请确认图片未损坏',
            )
    elif low in ('.jpg', '.jpeg'):
        if not head.startswith(b'\xff\xd8\xff'):
            raise EnterpriseServiceError(
                422, 'invalid_file_magic', 'JPG 图片文件头校验失败，请确认图片未损坏',
            )
    elif low in ('.txt', '.md'):
        if b'\x00' in raw_bytes[:65536]:
            raise EnterpriseServiceError(
                422, 'invalid_file_magic', '文本文件包含非法二进制字节，请上传纯文本或 Markdown 文件',
            )
    else:
        raise EnterpriseServiceError(
            422, 'unsupported_file_type', '仅支持 .pdf / .docx / .txt / .md / .png / .jpg / .jpeg 格式文件',
        )


def _infer_subject_name_from_text(
    text: str,
    subject_type: str,
    *,
    page_title: Optional[str] = None,
) -> Optional[str]:
    """当用户未手填名称时，从公开文档或官网正文确定性推断主体名称。"""
    corpus = (text or '').strip()
    clean_pt = _PAGE_TITLE_SUFFIX_RE.sub('', (page_title or '').strip()).strip(' -_|—《》[]【】')

    if subject_type == 'research_team':
        for pat in (_RT_INST_INFER_RE, _RT_INST_FALLBACK_RE):
            m = pat.search(corpus[:3000])
            if m:
                cand = m.group(1).strip('：:，,。；;（）() ')
                if 4 <= len(cand) <= MAX_NAME_CHARS:
                    return cand
    else:
        m_ent = _ENT_NAME_INFER_RE.search(corpus[:3000])
        if m_ent:
            cand = m_ent.group(1).strip('：:，,。；; ')
            if 4 <= len(cand) <= MAX_NAME_CHARS:
                return cand

    if 2 <= len(clean_pt) <= MAX_NAME_CHARS:
        return clean_pt

    for ln in corpus.splitlines()[:10]:
        cleaned = ln.strip().lstrip('#').strip('：: -_|—')
        cleaned = _PAGE_TITLE_SUFFIX_RE.sub('', cleaned).strip()
        if 3 <= len(cleaned) <= 80 and '：' not in cleaned and ':' not in cleaned:
            return cleaned
    return None


def _build_region_lookup_index(session: Session) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """构建 (region_code->region_name, [(alias_token, region_code), ...]) 映射（按词长倒序）。"""
    regions = dict_svc.load_regions(session)
    region_map = {r.region_code: r.region_name for r in regions}
    token_pairs: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()

    def _add(tok: str, code: str) -> None:
        t = (tok or '').strip()
        if len(t) < 2 or code == '000000':
            return
        key = (t, code)
        if key not in seen_pairs:
            seen_pairs.add(key)
            token_pairs.append(key)

    for row in regions:
        if row.region_code == '000000':
            continue
        _add(row.region_name, row.region_code)
        for suffix in ('特别行政区', '壮族自治区', '回族自治区', '维吾尔自治区', '自治区', '省', '市'):
            if row.region_name.endswith(suffix) and len(row.region_name) > len(suffix) + 1:
                _add(row.region_name[:-len(suffix)], row.region_code)
                break
        for alias in dict_svc._split_aliases(row.aliases):
            _add(alias, row.region_code)
        for extra in dict_svc._REGION_EXTRA_ALIASES.get(row.region_code, ()):
            _add(extra, row.region_code)

    token_pairs.sort(key=lambda item: (-len(item[0]), item[1]))
    return region_map, token_pairs


def _map_region_names_to_codes(
    session: Session,
    raw_items: Optional[list[Any]],
    *,
    exclude_code: Optional[str] = None,
) -> list[str]:
    """将省市中文名或 6 位编码列表精确映射为 regions 表标准 6 位编码。"""
    if not raw_items:
        return []
    region_map, token_pairs = _build_region_lookup_index(session)
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, str):
            continue
        val = raw.strip()
        if not val:
            continue
        code: Optional[str] = None
        if val in region_map and val != '000000':
            code = val
        else:
            for tok, r_code in token_pairs:
                if val == tok or tok in val:
                    code = r_code
                    break
        if code and code != exclude_code and code not in seen:
            seen.add(code)
            out.append(code)
    return out


def _scan_secondary_regions_in_text(
    session: Session,
    text: str,
    *,
    primary_region_code: Optional[str] = None,
) -> list[str]:
    """从文本中确定性识别全部协同省市编码（排除主地区与 000000）。"""
    if not text:
        return []
    _region_map, token_pairs = _build_region_lookup_index(session)
    found: list[str] = []
    seen: set[str] = set()
    for tok, code in token_pairs:
        if code == primary_region_code or code in seen:
            continue
        if tok in text:
            seen.add(code)
            found.append(code)
            if len(found) >= 6:
                break
    return found


def _split_cn_tags(raw: str, *, max_item_len: int = 64) -> list[str]:
    parts = [p.strip(' 。；;，,、·•-—()（）') for p in re.split(r'[、，,；;｜|/]+', raw or '')]
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        if 2 <= len(p) <= max_item_len and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _extract_research_meta_deterministic(
    session: Session,
    clean_name: str,
    corpus: str,
    *,
    primary_region_code: Optional[str] = None,
) -> dict[str, Any]:
    """确定性抽取高校科研团队 9 项公开 research_meta（0-Token，严禁隐私键）。"""
    combined = f'{clean_name}\n{corpus}'.strip()

    institution: Optional[str] = None
    for pat in (_RT_INST_INFER_RE, _RT_INST_FALLBACK_RE):
        m_inst = pat.search(combined)
        if m_inst:
            institution = m_inst.group(1).strip()[:256]
            break
    if not institution:
        institution = clean_name[:256] if clean_name else None

    leader_name: Optional[str] = None
    m_ldr = _LEADER_LABELED_RE.search(combined)
    if m_ldr:
        leader_name = m_ldr.group(1).strip()[:64]
    else:
        m_ldr2 = _LEADER_TITLE_BEFORE_RE.search(combined)
        if m_ldr2:
            cand = m_ldr2.group(1).strip()
            if cand not in ('主要', '核心', '团队', '中心', '学院', '大学', '依托', '科研'):
                leader_name = cand[:64]

    found_titles = [tok for tok in _TITLE_TOKENS if tok in combined]
    leader_title = ' / '.join(dict.fromkeys(found_titles[:3]))[:128] if found_titles else None

    research_fields: list[str] = []
    for m_rf in _RESEARCH_FIELD_SECTION_RE.finditer(combined):
        research_fields.extend(_split_cn_tags(m_rf.group(1), max_item_len=64))
    kw_hits = dict_svc._match_dict_values(combined, dict_svc.ALLOWED_KEYWORDS, dict_svc.KEYWORD_ALIASES)
    for extra_rf in ('工业互联网安全', '工控安全', '工业软件', '商用密码', '人工智能安全'):
        if extra_rf in combined and extra_rf not in research_fields:
            research_fields.append(extra_rf)
    research_fields = _merge_str_lists(research_fields, kw_hits)[:12]

    academic_roles: list[str] = []
    for m_ar in _ACADEMIC_ROLE_RE.finditer(combined):
        for seg in _split_cn_tags(m_ar.group(1), max_item_len=120):
            if any(k in seg for k in ('委员', '理事', '专家', '编委', '会长', '主任', '学会', '联盟', '协会', '标委会')):
                academic_roles.append(seg)
    academic_roles = _merge_str_lists(academic_roles)[:10]

    prior_projects: list[str] = []
    for m_pp in _PRIOR_PROJECT_RE.finditer(combined):
        seg = m_pp.group(1).strip('《》“”"\' ：:')
        if 4 <= len(seg) <= 120:
            prior_projects.append(seg)
    prior_projects = _merge_str_lists(prior_projects)[:10]

    awards: list[str] = []
    for m_aw in _AWARD_RE.finditer(combined):
        seg = m_aw.group(1).strip()
        if 4 <= len(seg) <= 120:
            awards.append(seg)
    awards = _merge_str_lists(awards)[:10]

    collab_enterprises: list[str] = []
    for m_cs in _COLLAB_SECTION_RE.finditer(combined):
        for seg in _split_cn_tags(m_cs.group(1), max_item_len=120):
            collab_enterprises.append(seg)
    for m_co in _ENT_NAME_INFER_RE.finditer(combined):
        co_name = m_co.group(1).strip()
        if co_name != clean_name and co_name != institution:
            collab_enterprises.append(co_name)
    collab_enterprises = _merge_str_lists(collab_enterprises)[:10]

    secondary_regions = _scan_secondary_regions_in_text(
        session,
        combined,
        primary_region_code=primary_region_code,
    )

    raw_meta = {
        'institution': institution,
        'leader_name': leader_name,
        'leader_title': leader_title,
        'research_fields': research_fields,
        'academic_roles': academic_roles,
        'prior_projects': prior_projects,
        'awards': awards,
        'collab_enterprises': collab_enterprises,
        'secondary_regions': secondary_regions,
    }
    return _validate_research_meta(session, raw_meta) or raw_meta


def _normalize_llm_research_meta(
    session: Session,
    raw_meta: Any,
    *,
    primary_region_code: Optional[str] = None,
) -> dict[str, Any]:
    """将大模型返回的 research_meta 清洗并映射到 9 键公开白名单。"""
    if not isinstance(raw_meta, dict):
        return {}
    out: dict[str, Any] = {}
    for sk, limit in _RESEARCH_META_STR_LIMITS.items():
        val = raw_meta.get(sk)
        if isinstance(val, str) and val.strip():
            out[sk] = val.strip()[:limit]
        else:
            out[sk] = None
    for lk in _RESEARCH_META_LIST_KEYS:
        val = raw_meta.get(lk)
        if lk == 'secondary_regions':
            raw_list = val if isinstance(val, list) else ([val] if isinstance(val, str) else [])
            out[lk] = _map_region_names_to_codes(session, raw_list, exclude_code=primary_region_code)
        elif isinstance(val, list):
            cleaned: list[str] = []
            seen: set[str] = set()
            for item in val:
                if not isinstance(item, str):
                    continue
                t = item.strip()[:128]
                if t and t not in seen:
                    seen.add(t)
                    cleaned.append(t)
            out[lk] = cleaned
        else:
            out[lk] = []
    return _validate_research_meta(session, out) or {}


def _merge_research_meta(
    session: Session,
    primary: Optional[dict[str, Any]],
    fallback: Optional[dict[str, Any]],
    *,
    primary_region_code: Optional[str] = None,
) -> dict[str, Any]:
    p = primary or {}
    f = fallback or {}
    merged: dict[str, Any] = {
        'institution': p.get('institution') or f.get('institution'),
        'leader_name': p.get('leader_name') or f.get('leader_name'),
        'leader_title': p.get('leader_title') or f.get('leader_title'),
        'research_fields': _merge_str_lists(list(p.get('research_fields') or []), list(f.get('research_fields') or [])),
        'academic_roles': _merge_str_lists(list(p.get('academic_roles') or []), list(f.get('academic_roles') or [])),
        'prior_projects': _merge_str_lists(list(p.get('prior_projects') or []), list(f.get('prior_projects') or [])),
        'awards': _merge_str_lists(list(p.get('awards') or []), list(f.get('awards') or [])),
        'collab_enterprises': _merge_str_lists(list(p.get('collab_enterprises') or []), list(f.get('collab_enterprises') or [])),
        'secondary_regions': _map_region_names_to_codes(
            session,
            _merge_str_lists(list(p.get('secondary_regions') or []), list(f.get('secondary_regions') or [])),
            exclude_code=primary_region_code,
        ),
    }
    return _validate_research_meta(session, merged) or merged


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


def _attach_intake_provenance(
    result: dict[str, Any],
    *,
    subject_type: str,
    input_source: str,
    file_discarded: bool,
    source_url_fetched: bool,
    privacy_masked_count: int,
) -> dict[str, Any]:
    prov = dict(result.get('provenance') or {})
    prov['input_source'] = input_source
    if file_discarded:
        prov['file_discarded'] = True
    if source_url_fetched:
        prov['source_url_fetched'] = True
    if privacy_masked_count > 0:
        prov['privacy_masked_count'] = privacy_masked_count
        prov['intro_sanitized'] = True
    result['provenance'] = prov
    draft = dict(result.get('draft') or {})
    draft['subject_type'] = subject_type
    result['draft'] = draft
    return result


def _resolve_primary_region_code(
    session: Session,
    clean_name: str,
    corpus: str,
) -> Optional[str]:
    """优先从主体名称与「所在地区/位于」语句确定主地区，避免协同地级市抢占直辖市/省主地区。"""
    if clean_name:
        rc, _ = dict_svc._match_region_from_text(session, clean_name)
        if rc:
            return rc
    if corpus:
        m_hint = _PRIMARY_REGION_HINT_RE.search(corpus[:2000])
        if m_hint:
            rc, _ = dict_svc._match_region_from_text(session, m_hint.group(1))
            if rc:
                return rc
        rc, _ = dict_svc._match_region_from_text(session, corpus)
        if rc:
            return rc
    return None


def _finalize_research_fallback_draft(
    session: Session,
    tenant_id: int,
    base_result: dict[str, Any],
    base_hit: bool,
    clean_name: str,
    corpus: str,
    *,
    mode: str,
    fallback_reason: Optional[str],
) -> dict[str, Any]:
    result = _build_fallback_draft(
        session,
        tenant_id,
        base_result,
        base_hit,
        clean_name,
        corpus,
        mode=mode,
        fallback_reason=fallback_reason,
    )
    region_map = dict_svc.get_region_map(session)
    industry_map = dict_svc.get_industry_map(session, selectable_only=True)
    draft = dict(result['draft'])
    draft['scale'] = None
    primary_rc = _resolve_primary_region_code(session, clean_name, corpus) or draft.get('region_code')
    if primary_rc:
        draft['region_code'] = primary_rc
        draft['region_name'] = region_map.get(primary_rc)
    if 'M73' in industry_map:
        draft['industry_code'] = 'M73'
        draft['industry_name'] = industry_map['M73']
    det_rm = _extract_research_meta_deterministic(
        session,
        clean_name,
        corpus,
        primary_region_code=draft.get('region_code'),
    )
    draft['research_meta'] = det_rm
    draft['keywords'] = _merge_str_lists(
        list(draft.get('keywords') or []),
        list(det_rm.get('research_fields') or []),
    )
    if not draft.get('region_code') and det_rm.get('secondary_regions'):
        first_rc = det_rm['secondary_regions'][0]
        draft['region_code'] = first_rc
        draft['region_name'] = region_map.get(first_rc)
    result['draft'] = draft
    result['attribute_status'] = dict_svc.build_attribute_status(
        region_code=draft.get('region_code'),
        industry_code=draft.get('industry_code'),
        scale=None,
        policy_types=list(draft.get('policy_types') or []),
        qualifications=list(draft.get('qualifications') or []),
        keywords=list(draft.get('keywords') or []),
        existing=result.get('attribute_status'),
    )
    return result


def smart_intake(
    session: Session,
    tenant_id: int,
    name: Optional[str] = '',
    intro: Optional[str] = None,
    gateway: Any = None,
    *,
    actor: Optional[dict] = None,
    subject_type: str = 'enterprise',
    source_url: Optional[str] = None,
    input_source: Optional[str] = None,
    file_discarded: bool = False,
    file_ext: Optional[str] = None,
    extra_privacy_masked: int = 0,
    resolver: Optional[Any] = None,
    http_client_factory: Optional[Any] = None,
) -> dict[str, Any]:
    """双轨智能建档（只返回草稿，绝不写入 enterprises / enterprise_profiles）。

    支持三种语料通道：公开文件阅后即焚解析 / 公开官网抓取 / 简介文本粘贴；
    支持企业与高校科研团队双主体结构化抽取与全量 PII 脱敏。
    """
    tid = _require_tenant_id(tenant_id)
    clean_subject_type = _validate_subject_type(subject_type, default='enterprise')

    raw_name = ''
    if name is not None:
        if not isinstance(name, str):
            raise EnterpriseServiceError(422, 'invalid_name', '主体名称必须是字符串')
        raw_name = name.strip()
        if len(raw_name) > MAX_NAME_CHARS:
            raise EnterpriseServiceError(422, 'invalid_name', f'主体名称长度须在 1~{MAX_NAME_CHARS} 字符之间')

    clean_intro = ''
    if intro is not None:
        if not isinstance(intro, str):
            raise EnterpriseServiceError(422, 'invalid_intro', '简介内容必须是字符串')
        clean_intro = intro.strip()

    clean_url = ''
    if source_url is not None:
        if not isinstance(source_url, str):
            raise EnterpriseServiceError(422, 'unsafe_public_url', '官网或主页链接必须是字符串')
        clean_url = source_url.strip()

    fetched_text = ''
    fetched_page_title: Optional[str] = None
    source_url_fetched = False
    if clean_url:
        fetched = safe_fetch_public_url(
            clean_url,
            resolver=resolver,
            http_client_factory=http_client_factory,
        )
        if not fetched.get('ok'):
            status_tag = str(fetched.get('status') or 'fetch_failed')
            err_msg = str(fetched.get('error') or '抓取公开页面失败，请上传简介 PDF/Word 或粘贴简介文本')
            raise EnterpriseServiceError(422, f'public_url_{status_tag}', err_msg)
        fetched_text = str(fetched.get('text') or '').strip()
        fetched_page_title = fetched.get('page_title')
        source_url_fetched = True

    combined_raw_intro = '\n'.join(part for part in (fetched_text, clean_intro) if part).strip()
    sanitized_intro, pii_stats = _sanitize_intake_text(combined_raw_intro)
    total_masked = int(extra_privacy_masked or 0) + sum(int(v or 0) for v in pii_stats.values())

    eff_input_source = input_source or (
        'official_url' if source_url_fetched else ('intro_text' if clean_intro else 'name_only')
    )

    if not raw_name and not sanitized_intro:
        raise EnterpriseServiceError(422, 'invalid_name', '请填写主体名称，或提供公开简介、官网链接或文件')

    inferred_name = raw_name or _infer_subject_name_from_text(
        sanitized_intro,
        clean_subject_type,
        page_title=fetched_page_title,
    )

    # 1) 企业主体且已给名称 + 无额外语料时，沿用既有预设/本租户档案零模型直出通道
    base_result: dict[str, Any] = {
        'draft': {
            'name': inferred_name or '',
            'region_code': None,
            'region_name': None,
            'industry_code': None,
            'industry_name': None,
            'scale': None,
            'policy_types': [],
            'qualifications': [],
            'keywords': [],
        },
        'attribute_status': dict_svc.build_attribute_status(
            region_code=None,
            industry_code=None,
            scale=None,
            policy_types=[],
            qualifications=[],
            keywords=[],
        ),
        'mode': 'dictionary',
        'fallback_reason': None,
        'provenance': {'source': 'dictionary', 'demo_card_matched': False, 'matched_fields': []},
        'needs_confirmation': True,
    }
    base_hit = False
    if inferred_name and clean_subject_type == 'enterprise':
        base_result, base_hit = _lookup_base_for_intake(session, tid, inferred_name)
        if base_hit and not sanitized_intro and not source_url_fetched and not file_discarded:
            _attach_intake_provenance(
                base_result,
                subject_type=clean_subject_type,
                input_source=eff_input_source,
                file_discarded=file_discarded,
                source_url_fetched=source_url_fetched,
                privacy_masked_count=total_masked,
            )
            if actor is not None:
                _write_audit(
                    session,
                    tenant_id=tid,
                    actor=actor,
                    action='enterprise_smart_intake',
                    target='enterprise:draft',
                    detail={
                        'name': inferred_name,
                        'subject_type': clean_subject_type,
                        'input_source': eff_input_source,
                        'mode': 'dictionary',
                        'fallback_reason': None,
                        'base_source': base_result['provenance'].get('source'),
                        'file_discarded': bool(file_discarded),
                    },
                )
            return base_result

    client, mode_hint, init_reason = _resolve_intake_gateway(gateway)
    if client is None:
        if not inferred_name:
            raise EnterpriseServiceError(422, 'invalid_name', '未能从提供内容中识别主体名称，请手动输入主体名称后重试')
        if clean_subject_type == 'research_team':
            result = _finalize_research_fallback_draft(
                session,
                tid,
                base_result,
                base_hit,
                inferred_name,
                sanitized_intro,
                mode=mode_hint,
                fallback_reason=init_reason,
            )
        else:
            result = _build_fallback_draft(
                session,
                tid,
                base_result,
                base_hit,
                inferred_name,
                sanitized_intro,
                mode=mode_hint,
                fallback_reason=init_reason,
            )
        _attach_intake_provenance(
            result,
            subject_type=clean_subject_type,
            input_source=eff_input_source,
            file_discarded=file_discarded,
            source_url_fetched=source_url_fetched,
            privacy_masked_count=total_masked,
        )
        if actor is not None:
            _write_audit(
                session,
                tenant_id=tid,
                actor=actor,
                action='enterprise_smart_intake',
                target='enterprise:draft',
                detail={
                    'name': inferred_name,
                    'subject_type': clean_subject_type,
                    'input_source': eff_input_source,
                    'file_ext': file_ext,
                    'file_discarded': bool(file_discarded),
                    'mode': mode_hint,
                    'fallback_reason': init_reason,
                    'privacy_masked_count': total_masked,
                },
            )
        return result

    llm_intro = sanitized_intro[:LLM_INTRO_BUDGET_CHARS]
    region_map = dict_svc.get_region_map(session)
    industry_map = dict_svc.get_industry_map(session, selectable_only=True)

    if clean_subject_type == 'research_team':
        system_prompt = (
            '你是高校科研团队公开画像结构化抽取助手。仅根据输入的科研团队名称与公开介绍抽取以下 JSON 字段，'
            '不要猜测或编造未提及的信息，严禁输出手机号、邮箱、出生日期、身份证号、银行卡、家庭住址或财务/合同原件等任何个人隐私或敏感字段。'
            '只返回合法 JSON 对象，字段仅限：name, region_code, industry_code, policy_types, '
            'keywords, qualifications, research_meta, attribute_status, provenance。'
            '其中 research_meta 仅允许 9 个公开键：institution（依托高校/机构）, leader_name（带头人姓名）, '
            'leader_title（职称/职务）, research_fields（核心研究方向列表）, academic_roles（学术/联盟任职列表）, '
            'prior_projects（代表性公开纵向项目列表）, awards（科技奖励与荣誉列表）, '
            'collab_enterprises（产学研协同企业列表）, secondary_regions（协同关联省市名称或 6 位编码列表）。'
            f'可选 region_code：{json.dumps(region_map, ensure_ascii=False)}；'
            f'可选 industry_code：{json.dumps(industry_map, ensure_ascii=False)}（科研团队默认 M73）；'
            f'可选 policy_types：{list(dict_svc.ALLOWED_POLICY_TYPES)}；'
            f'可选 keywords：{list(dict_svc.ALLOWED_KEYWORDS)}。'
            '未提及的字段请置 null 或 []。'
        )
        max_toks = 1000
    else:
        system_prompt = (
            '你是企业轻量画像结构化抽取助手。仅根据输入的企业名称和公开简介抽取以下 JSON 字段，'
            '不要猜测或编造未提及的信息，严禁输出财务、人员明细、社保、审计、证件、附件等敏感字段。'
            '只返回合法 JSON 对象，字段仅限：name, region_code, industry_code, scale, policy_types, '
            'keywords, qualifications, attribute_status, provenance。'
            f'可选 region_code：{json.dumps(region_map, ensure_ascii=False)}；'
            f'可选 industry_code：{json.dumps(industry_map, ensure_ascii=False)}；'
            f'可选 scale：{list(dict_svc.ALLOWED_SCALES)}；'
            f'可选 policy_types：{list(dict_svc.ALLOWED_POLICY_TYPES)}；'
            f'可选 qualifications：{list(dict_svc.ALLOWED_QUALIFICATIONS)}；'
            f'可选 keywords：{list(dict_svc.ALLOWED_KEYWORDS)}。'
            '未提及或不在选项内的编码请置 null 或 []。'
        )
        max_toks = 600

    user_prompt = json.dumps({'name': raw_name or inferred_name or '', 'intro': llm_intro}, ensure_ascii=False)

    fallback_reason: Optional[str] = None
    hook_attached = attach_llm_usage_hook(
        client,
        session,
        tenant_id=tid,
        user_id=(actor or {}).get('uid'),
        module='enterprise_intake',
        target_id=None,
    )
    resolved_name = raw_name or inferred_name or ''
    try:
        raw_content, raw_resp = _invoke_llm_with_timeout_raw(
            client,
            [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': user_prompt},
            ],
            max_tokens=max_toks,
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

        llm_name = parsed.get('name')
        if not raw_name and isinstance(llm_name, str) and llm_name.strip():
            resolved_name = llm_name.strip()[:MAX_NAME_CHARS]
        if not resolved_name:
            raise EnterpriseServiceError(422, 'invalid_name', '未能从提供内容中识别主体名称，请手动输入主体名称后重试')

        raw_region = parsed.get('region_code')
        llm_region = str(raw_region).strip() if isinstance(raw_region, str) and str(raw_region).strip() in region_map else None
        if llm_region is None and isinstance(raw_region, str) and raw_region.strip():
            mapped_r = _map_region_names_to_codes(session, [raw_region.strip()])
            llm_region = mapped_r[0] if mapped_r else None

        raw_industry = parsed.get('industry_code')
        llm_industry = str(raw_industry).strip() if isinstance(raw_industry, str) and str(raw_industry).strip() in industry_map else None

        llm_scale = None if clean_subject_type == 'research_team' else dict_svc.normalize_scale(parsed.get('scale'))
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
        scale = None if clean_subject_type == 'research_team' else (base_draft['scale'] or llm_scale)
        policy_types = _merge_str_lists(base_draft['policy_types'], llm_policy_types)
        qualifications = _merge_str_lists(base_draft['qualifications'], llm_qualifications)
        keywords = _merge_str_lists(base_draft['keywords'], llm_keywords)

        research_meta: Optional[dict[str, Any]] = None
        if clean_subject_type == 'research_team':
            if not industry_code and 'M73' in industry_map:
                industry_code = 'M73'
            if not region_code:
                region_code = _resolve_primary_region_code(session, resolved_name, sanitized_intro)
            llm_rm = _normalize_llm_research_meta(
                session,
                parsed.get('research_meta'),
                primary_region_code=region_code,
            )
            det_rm = _extract_research_meta_deterministic(
                session,
                resolved_name,
                sanitized_intro,
                primary_region_code=region_code,
            )
            research_meta = _merge_research_meta(
                session,
                llm_rm,
                det_rm,
                primary_region_code=region_code,
            )
            keywords = _merge_str_lists(keywords, list(research_meta.get('research_fields') or []))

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
        draft_obj: dict[str, Any] = {
            'name': resolved_name,
            'subject_type': clean_subject_type,
            'region_code': region_code,
            'region_name': region_map.get(region_code) if region_code else None,
            'industry_code': industry_code,
            'industry_name': industry_map.get(industry_code) if industry_code else None,
            'scale': scale,
            'policy_types': policy_types,
            'qualifications': qualifications,
            'keywords': keywords,
        }
        if clean_subject_type == 'research_team':
            draft_obj['research_meta'] = research_meta

        result = {
            'draft': draft_obj,
            'attribute_status': attr_status,
            'mode': 'llm',
            'fallback_reason': None,
            'provenance': {
                'source': 'llm',
                'dictionary_verified': True,
                'base_merged': base_hit,
                'intro_sanitized': bool(sanitized_intro != combined_raw_intro or total_masked > 0),
            },
            'needs_confirmation': True,
        }
    except EnterpriseServiceError:
        raise
    except FuturesTimeoutError:
        fallback_reason = 'llm_timeout'
        if not resolved_name:
            raise EnterpriseServiceError(422, 'invalid_name', '未能从提供内容中识别主体名称，请手动输入主体名称后重试')
        if clean_subject_type == 'research_team':
            result = _finalize_research_fallback_draft(
                session, tid, base_result, base_hit, resolved_name, sanitized_intro,
                mode='dictionary_fallback', fallback_reason=fallback_reason,
            )
        else:
            result = _build_fallback_draft(
                session, tid, base_result, base_hit, resolved_name, sanitized_intro,
                mode='dictionary_fallback', fallback_reason=fallback_reason,
            )
    except (ValueError, json.JSONDecodeError) as exc:
        fallback_reason = fallback_reason or f'invalid_llm_output:{str(exc)[:64]}'
        if not resolved_name:
            raise EnterpriseServiceError(422, 'invalid_name', '未能从提供内容中识别主体名称，请手动输入主体名称后重试')
        if clean_subject_type == 'research_team':
            result = _finalize_research_fallback_draft(
                session, tid, base_result, base_hit, resolved_name, sanitized_intro,
                mode='dictionary_fallback', fallback_reason=fallback_reason,
            )
        else:
            result = _build_fallback_draft(
                session, tid, base_result, base_hit, resolved_name, sanitized_intro,
                mode='dictionary_fallback', fallback_reason=fallback_reason,
            )
    except Exception as exc:
        fallback_reason = f'llm_error:{type(exc).__name__}'
        if not resolved_name:
            raise EnterpriseServiceError(422, 'invalid_name', '未能从提供内容中识别主体名称，请手动输入主体名称后重试')
        if clean_subject_type == 'research_team':
            result = _finalize_research_fallback_draft(
                session, tid, base_result, base_hit, resolved_name, sanitized_intro,
                mode='dictionary_fallback', fallback_reason=fallback_reason,
            )
        else:
            result = _build_fallback_draft(
                session, tid, base_result, base_hit, resolved_name, sanitized_intro,
                mode='dictionary_fallback', fallback_reason=fallback_reason,
            )
    finally:
        if hook_attached and callable(getattr(client, 'set_usage_hook', None)):
            try:
                client.set_usage_hook(None)
            except Exception:
                pass

    _attach_intake_provenance(
        result,
        subject_type=clean_subject_type,
        input_source=eff_input_source,
        file_discarded=file_discarded,
        source_url_fetched=source_url_fetched,
        privacy_masked_count=total_masked,
    )
    if actor is not None:
        _write_audit(
            session,
            tenant_id=tid,
            actor=actor,
            action='enterprise_smart_intake',
            target='enterprise:draft',
            detail={
                'name': result['draft']['name'],
                'subject_type': clean_subject_type,
                'input_source': eff_input_source,
                'file_ext': file_ext,
                'file_discarded': bool(file_discarded),
                'mode': result['mode'],
                'fallback_reason': result['fallback_reason'],
                'privacy_masked_count': total_masked,
            },
        )
    return result


def smart_intake_from_file(
    session: Session,
    tenant_id: int,
    *,
    raw_bytes: bytes,
    filename: str,
    subject_type: str = 'enterprise',
    name: Optional[str] = None,
    gateway: Any = None,
    actor: Optional[dict] = None,
) -> dict[str, Any]:
    """C9.19 · 公开简介文件阅后即焚解析与智能建档（绝不落盘 data/，绝不入附件表）。"""
    _require_tenant_id(tenant_id)
    clean_subject_type = _validate_subject_type(subject_type, default='enterprise')
    if not raw_bytes:
        raise EnterpriseServiceError(422, 'empty_file', '上传文件内容不能为空')
    if len(raw_bytes) > _INTAKE_MAX_UPLOAD_BYTES:
        raise EnterpriseServiceError(413, 'file_too_large', '公开简介文件大小不能超过 20 MB')

    ext = Path((filename or '').replace('\\', '/')).suffix.lower()
    if ext not in _INTAKE_ALLOWED_UPLOAD_EXTS:
        raise EnterpriseServiceError(
            422,
            'unsupported_file_type',
            '仅支持 .pdf / .docx / .txt / .md / .png / .jpg / .jpeg 格式的公开简介文件',
        )
    _validate_intake_file_magic(ext, raw_bytes)

    extracted_text = ''
    with tempfile.TemporaryDirectory(prefix='pg_intake_') as tmp_dir:
        tmp_root = Path(tmp_dir)
        tmp_path = tmp_root / f'intake_doc{ext}'
        try:
            tmp_path.write_bytes(raw_bytes)
            parsed = parse_document(str(tmp_path))
            extracted_text = (getattr(parsed, 'text', '') or '').strip()
        except ValueError as exc:
            raise EnterpriseServiceError(422, 'file_parse_failed', f'文件内容无法识别：{exc}') from exc
        except RuntimeError as exc:
            raise EnterpriseServiceError(422, 'file_parse_failed', f'文件解析失败，请确认文件未损坏或未加密：{exc}') from exc
        finally:
            for item in tmp_root.glob('*'):
                try:
                    if item.is_file():
                        item.unlink(missing_ok=True)
                except OSError:
                    pass

    if len(extracted_text) < 5:
        raise EnterpriseServiceError(
            422,
            'empty_document_text',
            '未能从文件中提取到有效文字，请确认不是空白文件或纯图扫描件',
        )

    sanitized_text, pre_stats = _sanitize_intake_text(extracted_text)
    pre_masked = sum(int(v or 0) for v in pre_stats.values())
    return smart_intake(
        session,
        tenant_id,
        name=name or '',
        intro=sanitized_text,
        gateway=gateway,
        actor=actor,
        subject_type=clean_subject_type,
        input_source='file_upload',
        file_discarded=True,
        file_ext=ext,
        extra_privacy_masked=pre_masked,
    )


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
