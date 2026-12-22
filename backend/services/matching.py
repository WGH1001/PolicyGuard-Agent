# -*- coding: utf-8 -*-
"""C4 政策匹配业务服务（租户隔离、批量查询无 N+1、快照防过期、纯确定性）。"""
from __future__ import annotations

from datetime import date, datetime
import time
from typing import Any, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.models import (ApplicationWindow, AuditLog, Enterprise,
                            EnterpriseProfile, ImportBatch, Policy,
                            PolicyIndustry, PolicyMatch)
from backend.services import dictionary as dict_svc
from backend.services.enterprise import EnterpriseServiceError
from core.matching import is_subject_excluded, load_matching_weights, rank_matches, score_pair

DUE_SOON_DAYS = 30


def _require_tenant_id(tenant_id: Any) -> int:
    if tenant_id is None:
        raise EnterpriseServiceError(401, 'tenant_missing', '登录凭据缺少租户信息')
    return int(tenant_id)


def _resolve_target_profile(
    session: Session,
    tenant_id: int,
    profile_id: Optional[int] = None,
) -> tuple[Enterprise, EnterpriseProfile]:
    """解析目标企业与 1:1 画像：严守租户隔离与已确认约束。"""
    tid = _require_tenant_id(tenant_id)
    query = session.query(Enterprise).filter(Enterprise.tenant_id == tid)
    if profile_id is not None:
        ent = query.filter(Enterprise.id == int(profile_id)).first()
        if ent is None:
            raise EnterpriseServiceError(404, 'enterprise_not_found', '企业档案不存在')
    else:
        ent = query.filter(
            Enterprise.is_active.is_(True),
            Enterprise.archived_at.is_(None),
        ).first()
        if ent is None:
            raise EnterpriseServiceError(404, 'no_active_enterprise', '当前租户尚未激活任何企业画像')

    if ent.archived_at is not None:
        raise EnterpriseServiceError(409, 'enterprise_archived', '已归档企业不可用于政策匹配')
    if (ent.profile_status or 'draft') != 'confirmed':
        raise EnterpriseServiceError(409, 'profile_not_confirmed', '请先人工确认企业画像的地区与行业后再进行政策匹配')

    prof = (
        session.query(EnterpriseProfile)
        .filter(
            EnterpriseProfile.tenant_id == tid,
            EnterpriseProfile.enterprise_id == ent.id,
        )
        .first()
    )
    if prof is None:
        raise EnterpriseServiceError(409, 'profile_not_confirmed', '企业画像尚未初始化确认，请先完成画像确认')
    return ent, prof


def _load_policy_bundle(session: Session) -> tuple[list[Policy], dict[str, list[str]], dict[str, list[dict[str, Any]]]]:
    """一次批量查清政策主表、行业映射与申报窗口，杜绝 N+1。"""
    policies = session.query(Policy).all()
    ind_rows = session.query(PolicyIndustry.policy_id, PolicyIndustry.industry_code).all()
    ind_map: dict[str, list[str]] = {}
    for policy_id, industry_code in ind_rows:
        ind_map.setdefault(policy_id, []).append(industry_code)

    win_rows = session.query(ApplicationWindow).order_by(ApplicationWindow.open_at.asc()).all()
    win_map: dict[str, list[dict[str, Any]]] = {}
    for row in win_rows:
        win_map.setdefault(row.policy_id, []).append({
            'window_id': row.window_id,
            'batch_no': row.batch_no,
            'open_at': row.open_at.isoformat() if row.open_at else None,
            'close_at': row.close_at.isoformat() if row.close_at else None,
        })
    return policies, ind_map, win_map


def _build_profile_adapter(
    ent: Enterprise,
    prof: EnterpriseProfile,
    *,
    region_map: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """适配单值 industry_code 及双主体 research_meta 为匹配引擎支持的字典结构。"""
    industry_code = prof.industry_code or ent.industry_code
    return {
        'enterprise_id': ent.id,
        'subject_type': (ent.subject_type or 'enterprise'),
        'region_code': prof.region_code or ent.region_code,
        'industry_code': industry_code,
        'industry_codes': [industry_code] if industry_code else [],
        'policy_types': list(prof.policy_types or []) if isinstance(prof.policy_types, list) else [],
        'keywords': list(prof.keywords or []) if isinstance(prof.keywords, list) else [],
        'research_meta': dict(prof.research_meta) if isinstance(prof.research_meta, dict) else None,
        'region_name_map': region_map or {},
    }


def _count_tiers(items: list[dict[str, Any]]) -> dict[str, int]:
    strong = sum(1 for it in items if it['relevance'] == 'strong')
    possible = sum(1 for it in items if it['relevance'] == 'possible')
    low = sum(1 for it in items if it['relevance'] == 'low')
    closed = sum(1 for it in items if it.get('window_closed'))
    return {
        'strong': strong,
        'possible': possible,
        'low': low,
        'closed': closed,
        'total': len(items),
    }


def _profile_summary(session: Session, ent: Enterprise, prof: EnterpriseProfile) -> dict[str, Any]:
    region_map = dict_svc.get_region_map(session)
    industry_map = dict_svc.get_industry_map(session, selectable_only=True)
    region_code = prof.region_code or ent.region_code
    industry_code = prof.industry_code or ent.industry_code
    return {
        'enterprise_id': ent.id,
        'name': ent.name,
        'subject_type': (ent.subject_type or 'enterprise'),
        'region_code': region_code,
        'region_name': region_map.get(region_code) if region_code else None,
        'industry_code': industry_code,
        'industry_name': industry_map.get(industry_code) if industry_code else None,
        'scale': prof.scale,
        'policy_types': list(prof.policy_types or []) if isinstance(prof.policy_types, list) else [],
        'keywords': list(prof.keywords or []) if isinstance(prof.keywords, list) else [],
        'qualifications': list(prof.qualifications or []) if isinstance(prof.qualifications, list) else [],
        'research_meta': dict(prof.research_meta) if isinstance(prof.research_meta, dict) else None,
        'profile_status': ent.profile_status or 'draft',
        'is_active': bool(ent.is_active),
    }


def _compute_all_for_profile_with_stats(
    session: Session,
    ent: Enterprise,
    prof: EnterpriseProfile,
    *,
    as_of: date,
    include_closed: bool,
) -> tuple[list[dict[str, Any]], int, int, int]:
    """返回 (排序后的匹配项, 关闭项被过滤数, 主体不符被过滤数, 参与计算的政策总数)。"""
    weights = load_matching_weights()
    region_map = dict_svc.get_region_map(session)
    adapter = _build_profile_adapter(ent, prof, region_map=region_map)
    policies, ind_map, win_map = _load_policy_bundle(session)

    matched: list[dict[str, Any]] = []
    closed_excluded = 0
    subject_excluded = 0
    for policy in policies:
        industries = ind_map.get(policy.policy_id, [])
        res = score_pair(
            adapter,
            policy,
            industries,
            as_of=as_of,
            include_closed=include_closed,
            weights=weights,
        )
        if res is None:
            if is_subject_excluded(adapter, policy):
                subject_excluded += 1
            elif not include_closed:
                # 仅在主体/地区/行业均通过时统计被窗口过滤的关闭项
                probe = score_pair(
                    adapter,
                    policy,
                    industries,
                    as_of=as_of,
                    include_closed=True,
                    weights=weights,
                )
                if probe is not None and probe.get('window_closed'):
                    closed_excluded += 1
            continue
        res['application_windows'] = win_map.get(policy.policy_id, [])
        matched.append(res)

    ranked = rank_matches(matched)
    return ranked, closed_excluded, subject_excluded, len(policies)


def _compute_all_for_profile(
    session: Session,
    ent: Enterprise,
    prof: EnterpriseProfile,
    *,
    as_of: date,
    include_closed: bool,
) -> tuple[list[dict[str, Any]], int, int]:
    """向后兼容 3 元组包装：返回 (排序后的匹配项, 关闭项被过滤数, 参与计算的政策总数)。"""
    ranked, closed_excluded, _subject_excluded, total_scanned = _compute_all_for_profile_with_stats(
        session, ent, prof, as_of=as_of, include_closed=include_closed,
    )
    return ranked, closed_excluded, total_scanned


def query_matches(
    session: Session,
    tenant_id: int,
    profile_id: Optional[int] = None,
    as_of: Optional[date] = None,
    include_closed: bool = False,
    *,
    tier: Optional[str] = None,
    keyword: Optional[str] = None,
) -> dict[str, Any]:
    """纯读政策匹配（零副作用、可按任意 as_of 复算）。"""
    t0 = time.perf_counter()
    ref_date = as_of or date.today()
    ent, prof = _resolve_target_profile(session, tenant_id, profile_id)
    ranked, closed_excluded, subject_excluded, total_scanned = _compute_all_for_profile_with_stats(
        session, ent, prof, as_of=ref_date, include_closed=include_closed,
    )

    counts = _count_tiers(ranked)
    counts['closed_excluded'] = closed_excluded
    counts['subject_excluded'] = subject_excluded

    filtered = ranked
    if tier in ('strong', 'possible', 'low'):
        filtered = [it for it in filtered if it['relevance'] == tier]
    clean_kw = (keyword or '').strip().lower()
    if clean_kw:
        filtered = [
            it for it in filtered
            if clean_kw in (it.get('title') or '').lower()
            or clean_kw in (it.get('issuer') or '').lower()
            or clean_kw in (it.get('document_no') or '').lower()
        ]

    elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
    return {
        'profile': _profile_summary(session, ent, prof),
        'as_of': ref_date.isoformat(),
        'include_closed': bool(include_closed),
        'counts': counts,
        'total_policies_scanned': total_scanned,
        'items': filtered,
        'elapsed_ms': elapsed_ms,
    }


def _policy_corpus_state(session: Session) -> tuple[int, Optional[datetime]]:
    """返回全局政策库 (政策总数, 最新变更时间)，用于校验匹配快照新鲜度。"""
    pol_count, max_created, max_updated, max_verified = session.query(
        func.count(Policy.policy_id),
        func.max(Policy.created_at),
        func.max(Policy.updated_at),
        func.max(Policy.last_verified_at),
    ).one()
    max_batch_ts = session.query(func.max(ImportBatch.imported_at)).scalar()
    candidates = [
        ts for ts in (max_created, max_updated, max_verified, max_batch_ts)
        if ts is not None
    ]
    return int(pol_count or 0), (max(candidates) if candidates else None)


def refresh_matches(
    session: Session,
    tenant_id: int,
    profile_id: Optional[int] = None,
    as_of: Optional[date] = None,
    include_closed: bool = False,
    *,
    actor: Optional[dict] = None,
) -> dict[str, Any]:
    """重算并持久化当前租户+企业的 policy_matches 快照（全量替换本企业旧快照）。"""
    t0 = time.perf_counter()
    tid = _require_tenant_id(tenant_id)
    ref_date = as_of or date.today()
    ent, prof = _resolve_target_profile(session, tid, profile_id)
    corpus_count, corpus_latest_at = _policy_corpus_state(session)
    corpus_latest_iso = corpus_latest_at.isoformat() if corpus_latest_at is not None else None
    ranked, closed_excluded, subject_excluded, total_scanned = _compute_all_for_profile_with_stats(
        session, ent, prof, as_of=ref_date, include_closed=include_closed,
    )

    now = datetime.now()
    session.query(PolicyMatch).filter(
        PolicyMatch.tenant_id == tid,
        PolicyMatch.enterprise_id == ent.id,
    ).delete(synchronize_session=False)

    for item in ranked:
        session.add(PolicyMatch(
            tenant_id=tid,
            enterprise_id=ent.id,
            policy_id=item['policy_id'],
            score=item['score'],
            band=item['relevance'],
            reasons=item['match_reasons'],
            matched_conditions={
                'as_of': ref_date.isoformat(),
                'include_closed': bool(include_closed),
                'matched_fields': item['matched_fields'],
                'matched_keywords': item['matched_keywords'],
                'score_breakdown': {k: format(v, 'f') for k, v in item['score_breakdown'].items()},
                'window_closed': item['window_closed'],
                'window_reason': item['window_reason'],
                'content_status': item['content_status'],
                'application_mode_hint': item.get('application_mode_hint'),
                'snapshot_closed_excluded': closed_excluded,
                'snapshot_subject_excluded': subject_excluded,
                'snapshot_policy_count': corpus_count,
                'snapshot_policy_latest_at': corpus_latest_iso,
            },
            computed_at=now,
        ))

    counts = _count_tiers(ranked)
    counts['closed_excluded'] = closed_excluded
    counts['subject_excluded'] = subject_excluded

    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'system'),
        role=str((actor or {}).get('role') or 'system'),
        tenant_id=tid,
        action='policy_match_refresh',
        target=f'enterprise:{ent.id}',
        detail=f'as_of={ref_date.isoformat()}, include_closed={bool(include_closed)}, total={counts["total"]}',
        created_at=now,
    ))
    session.flush()

    elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
    return {
        'profile': _profile_summary(session, ent, prof),
        'as_of': ref_date.isoformat(),
        'include_closed': bool(include_closed),
        'counts': counts,
        'total_policies_scanned': total_scanned,
        'items': ranked,
        'elapsed_ms': elapsed_ms,
        'computed_at': now.isoformat(),
    }


def _snapshot_is_fresh(
    rows: list[PolicyMatch],
    ent: Enterprise,
    prof: EnterpriseProfile,
    ref_date: date,
    *,
    policy_count: int,
    policy_latest_at: Optional[datetime],
) -> bool:
    """快照仅在画像/全局政策库均未变更、同 as_of 自然日且未混入关闭项时复用。"""
    if not rows:
        return False
    latest_profile_ts = max(
        ts for ts in (ent.updated_at, prof.updated_at, prof.confirmed_at) if ts is not None
    ) if any(ts is not None for ts in (ent.updated_at, prof.updated_at, prof.confirmed_at)) else None
    policy_latest_iso = policy_latest_at.isoformat() if policy_latest_at is not None else None

    for row in rows:
        if row.computed_at is None:
            return False
        if row.computed_at.date() != ref_date:
            return False
        if latest_profile_ts is not None and row.computed_at < latest_profile_ts:
            return False
        if policy_latest_at is not None and row.computed_at < policy_latest_at:
            return False
        meta = row.matched_conditions if isinstance(row.matched_conditions, dict) else {}
        if meta.get('as_of') != ref_date.isoformat():
            return False
        if bool(meta.get('include_closed', False)):
            return False
        if meta.get('snapshot_policy_count') != policy_count:
            return False
        if meta.get('snapshot_policy_latest_at') != policy_latest_iso:
            return False
    return True


def get_match_summary(
    session: Session,
    tenant_id: int,
    as_of: Optional[date] = None,
) -> dict[str, Any]:
    """工作台真实匹配统计：无激活/未确认时温和返回 zero 计数；快照过期自动实时快算。"""
    t0 = time.perf_counter()
    tid = _require_tenant_id(tenant_id)
    ref_date = as_of or date.today()
    empty_counts = {
        'strong': 0, 'possible': 0, 'low': 0, 'closed': 0,
        'closed_excluded': 0, 'subject_excluded': 0, 'total': 0,
    }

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
        return {
            'active': False,
            'confirmed': False,
            'profile_name': None,
            'profile_status': None,
            'as_of': ref_date.isoformat(),
            'counts': empty_counts,
            'due_soon_count': 0,
            'source': 'none',
            'elapsed_ms': int(round((time.perf_counter() - t0) * 1000)),
        }

    prof = (
        session.query(EnterpriseProfile)
        .filter(
            EnterpriseProfile.tenant_id == tid,
            EnterpriseProfile.enterprise_id == ent.id,
        )
        .first()
    )
    if (ent.profile_status or 'draft') != 'confirmed' or prof is None:
        return {
            'active': True,
            'confirmed': False,
            'profile_name': ent.name,
            'profile_status': ent.profile_status or 'draft',
            'as_of': ref_date.isoformat(),
            'counts': empty_counts,
            'due_soon_count': 0,
            'source': 'none',
            'elapsed_ms': int(round((time.perf_counter() - t0) * 1000)),
        }

    # 先查快照并严格校验画像与全局政策库新鲜度
    corpus_count, corpus_latest_at = _policy_corpus_state(session)
    snap_rows = (
        session.query(PolicyMatch)
        .filter(
            PolicyMatch.tenant_id == tid,
            PolicyMatch.enterprise_id == ent.id,
        )
        .all()
    )
    if _snapshot_is_fresh(
        snap_rows,
        ent,
        prof,
        ref_date,
        policy_count=corpus_count,
        policy_latest_at=corpus_latest_at,
    ):
        strong = sum(1 for r in snap_rows if r.band == 'strong')
        possible = sum(1 for r in snap_rows if r.band == 'possible')
        low = sum(1 for r in snap_rows if r.band == 'low')
        pol_ids = [r.policy_id for r in snap_rows]
        deadlines = dict(
            session.query(Policy.policy_id, Policy.deadline)
            .filter(Policy.policy_id.in_(pol_ids))
            .all()
        ) if pol_ids else {}
        due_soon = sum(
            1 for dl in deadlines.values()
            if dl is not None and 0 <= (dl - ref_date).days <= DUE_SOON_DAYS
        )
        first_meta = snap_rows[0].matched_conditions if isinstance(snap_rows[0].matched_conditions, dict) else {}
        snap_closed_excluded = int(first_meta.get('snapshot_closed_excluded') or 0)
        snap_subject_excluded = int(first_meta.get('snapshot_subject_excluded') or 0)
        return {
            'active': True,
            'confirmed': True,
            'profile_name': ent.name,
            'profile_status': 'confirmed',
            'as_of': ref_date.isoformat(),
            'counts': {
                'strong': strong,
                'possible': possible,
                'low': low,
                'closed': 0,
                'closed_excluded': snap_closed_excluded,
                'subject_excluded': snap_subject_excluded,
                'total': len(snap_rows),
            },
            'due_soon_count': due_soon,
            'source': 'snapshot',
            'elapsed_ms': int(round((time.perf_counter() - t0) * 1000)),
        }

    # 快照缺失或已过期：实时内存快算，确保与 /api/matches 严格一致
    ranked, closed_excluded, subject_excluded, _total_scanned = _compute_all_for_profile_with_stats(
        session, ent, prof, as_of=ref_date, include_closed=False,
    )
    counts = _count_tiers(ranked)
    counts['closed_excluded'] = closed_excluded
    counts['subject_excluded'] = subject_excluded
    due_soon = sum(
        1 for it in ranked
        if it.get('deadline') is not None and 0 <= (it['deadline'] - ref_date).days <= DUE_SOON_DAYS
    )
    return {
        'active': True,
        'confirmed': True,
        'profile_name': ent.name,
        'profile_status': 'confirmed',
        'as_of': ref_date.isoformat(),
        'counts': counts,
        'due_soon_count': due_soon,
        'source': 'live',
        'elapsed_ms': int(round((time.perf_counter() - t0) * 1000)),
    }
