# -*- coding: utf-8 -*-
"""C2 激活画像读取与人工确认服务（严守 tenant_id 隔离与 UNKNOWN 保护）。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy.orm import Session

from backend.models import Enterprise, EnterpriseProfile
from backend.services import dictionary as dict_svc
from backend.services import enterprise as ent_svc


def get_active_profile(session: Session, tenant_id: int) -> Optional[dict[str, Any]]:
    """读取当前租户唯一激活的未归档企业与画像；无激活企业返回 None。"""
    tid = ent_svc._require_tenant_id(tenant_id)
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
        return None
    prof = (
        session.query(EnterpriseProfile)
        .filter(
            EnterpriseProfile.tenant_id == tid,
            EnterpriseProfile.enterprise_id == ent.id,
        )
        .first()
    )
    region_map = dict_svc.get_region_map(session)
    industry_map = dict_svc.get_industry_map(session, selectable_only=True)
    return ent_svc.serialize_enterprise(ent, prof, region_map, industry_map)


def confirm_profile(
    session: Session,
    tenant_id: int,
    enterprise_id: int,
    payload: dict[str, Any],
    actor: dict,
) -> dict[str, Any]:
    """人工确认企业轻量画像（地区/行业必填并过字典校验，空字段不得标记 KNOWN）。"""
    tid = ent_svc._require_tenant_id(tenant_id)
    clean_payload = ent_svc.validate_raw_payload(
        payload,
        allowed_keys=ent_svc._ALLOWED_PROFILE_CONFIRM_KEYS,
    )

    ent = (
        session.query(Enterprise)
        .filter(Enterprise.tenant_id == tid, Enterprise.id == int(enterprise_id))
        .first()
    )
    if ent is None:
        raise ent_svc.EnterpriseServiceError(404, 'enterprise_not_found', '企业档案不存在')
    if ent.archived_at is not None:
        raise ent_svc.EnterpriseServiceError(409, 'enterprise_archived', '已归档企业不可确认画像')

    subject_type = (
        ent_svc._validate_subject_type(
            clean_payload.get('subject_type'),
            default=(ent.subject_type or 'enterprise'),
        )
        if 'subject_type' in clean_payload
        else (ent.subject_type or 'enterprise')
    )
    raw_ind = clean_payload.get('industry_code')
    if subject_type == 'research_team' and (raw_ind is None or not str(raw_ind).strip()):
        ind_map = dict_svc.get_industry_map(session, selectable_only=True)
        raw_ind = 'M73' if 'M73' in ind_map else ('I65' if 'I65' in ind_map else next(iter(ind_map.keys()), None))

    region_code, industry_code = ent_svc._validate_region_and_industry(
        session,
        clean_payload.get('region_code'),
        raw_ind,
        required=True,
    )
    scale = ent_svc._validate_scale(clean_payload.get('scale'))
    policy_types = ent_svc._ensure_str_list(clean_payload.get('policy_types'), '政策类型')
    keywords = ent_svc._ensure_str_list(clean_payload.get('keywords'), '关键词')
    qualifications = ent_svc._ensure_str_list(clean_payload.get('qualifications'), '已有资质')
    research_meta_provided = 'research_meta' in clean_payload
    research_meta = (
        ent_svc._validate_research_meta(session, clean_payload.get('research_meta'))
        if research_meta_provided
        else None
    )
    attr_hints = ent_svc._validate_attr_hints(clean_payload.get('attributes'))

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
    ent.subject_type = subject_type
    ent.region_code = region_code
    ent.industry_code = industry_code
    ent.profile_status = 'confirmed'
    ent.updated_at = now

    prof = (
        session.query(EnterpriseProfile)
        .filter(EnterpriseProfile.tenant_id == tid, EnterpriseProfile.enterprise_id == ent.id)
        .first()
    )
    if prof is None:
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
            provenance={'source': 'user_confirmed', 'confirmed_by': str((actor or {}).get('sub') or '')},
            confirmed_at=now,
            updated_at=now,
        )
        session.add(prof)
    else:
        existing_prov = dict(prof.provenance) if isinstance(prof.provenance, dict) else {}
        existing_prov.update({
            'confirmed_by': str((actor or {}).get('sub') or ''),
            'confirmed_source': 'user_confirmed',
        })
        prof.region_code = region_code
        prof.industry_code = industry_code
        prof.scale = scale
        prof.policy_types = policy_types
        prof.qualifications = qualifications
        prof.keywords = keywords
        if research_meta_provided:
            prof.research_meta = research_meta
        prof.attributes = attr_status
        prof.provenance = existing_prov
        prof.confirmed_at = now
        prof.updated_at = now

    ent_svc._write_audit(
        session,
        tenant_id=tid,
        actor=actor,
        action='profile_confirm',
        target=f'enterprise:{ent.id}',
        detail={
            'enterprise_id': ent.id,
            'region_code': region_code,
            'industry_code': industry_code,
            'has_scale': bool(scale),
            'policy_type_count': len(policy_types),
            'keyword_count': len(keywords),
            'qualification_count': len(qualifications),
        },
    )
    session.flush()

    region_map = dict_svc.get_region_map(session)
    industry_map = dict_svc.get_industry_map(session, selectable_only=True)
    return ent_svc.serialize_enterprise(ent, prof, region_map, industry_map)
