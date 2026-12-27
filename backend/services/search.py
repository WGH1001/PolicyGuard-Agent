# -*- coding: utf-8 -*-
"""C8.5b · 全站联合检索与确定性排序服务（零跨租户泄露、零内部码外露）。"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from backend.models import Enterprise, EnterpriseProfile, Policy, QaRecord, WatchlistItem
from backend.services.enterprise import EnterpriseServiceError
from backend.services.policy_guard import LINK_ONLY_LABEL

VALID_SEARCH_CATEGORIES = ('all', 'policy', 'watchlist', 'qa', 'enterprise')
VALID_SORT_BY = ('relevance', 'time_desc', 'time_asc')
_DOMAIN_RANK = {'policy': 0, 'watchlist': 1, 'qa': 2, 'enterprise': 3}
_CATEGORY_LABELS = {
    'policy': '政策库',
    'watchlist': '关注台账',
    'qa': '政策问答',
    'enterprise': '主体画像',
}
_POLICY_STATUS_LABELS = {
    'active': '现行',
    'revised': '修订',
    'repealed': '废止',
    'superseded': '被替代',
    'closed': '已截止',
}
_WATCHLIST_STATUS_LABELS = {
    'evaluating': '待评估',
    'preparing': '准备中',
    'submitted': '已申报',
    'completed': '已办结',
    'expired': '已失效',
}


def _to_timestamp(val: date | datetime | None) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.timestamp()
    return datetime(val.year, val.month, val.day).timestamp()


def _date_label(val: date | datetime | None) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date().isoformat()
    return val.isoformat()


def _score_hit(kw_low: str, title: str, secondary: list[tuple[str, str]]) -> tuple[int, str]:
    title_low = (title or '').lower()
    if title_low == kw_low:
        return 100, '标题'
    if title_low.startswith(kw_low):
        return 80, '标题'
    if kw_low in title_low:
        return 60, '标题'
    score = 0
    first_field = '内容'
    for field_label, raw_val in secondary:
        val_low = (raw_val or '').lower()
        if val_low and kw_low in val_low:
            if score == 0:
                first_field = field_label
                score = 35
            else:
                score = min(55, score + 10)
    return score, first_field


def _make_snippet(text: Optional[str], kw: str, max_len: int = 120) -> str:
    clean = ' '.join(str(text or '').split())
    if not clean:
        return ''
    idx = clean.lower().find(kw.lower())
    if idx == -1 or len(clean) <= max_len:
        return clean[:max_len] + ('…' if len(clean) > max_len else '')
    start = max(0, idx - 30)
    end = min(len(clean), start + max_len)
    prefix = '…' if start > 0 else ''
    suffix = '…' if end < len(clean) else ''
    return f'{prefix}{clean[start:end]}{suffix}'


def search_all(
    session: Session,
    tenant_id: int,
    *,
    q: Optional[str],
    category: str = 'all',
    policy_status: Optional[str] = None,
    sort_by: str = 'relevance',
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    tid = int(tenant_id)
    cat = (category or 'all').strip() or 'all'
    if cat not in VALID_SEARCH_CATEGORIES:
        raise EnterpriseServiceError(422, 'invalid_search_category', f'不支持的搜索分类：{cat}')
    sort_mode = (sort_by or 'relevance').strip() or 'relevance'
    if sort_mode not in VALID_SORT_BY:
        raise EnterpriseServiceError(422, 'invalid_sort_by', f'不支持的排序方式：{sort_mode}')
    if page < 1 or page_size < 1 or page_size > 100:
        raise EnterpriseServiceError(422, 'invalid_pagination', '分页参数非法：page >= 1 且 1 <= page_size <= 100')

    kw = (q or '').strip()
    empty_counts = {c: 0 for c in VALID_SEARCH_CATEGORIES}
    if not kw:
        return {
            'query': '',
            'category': cat,
            'sort_by': sort_mode,
            'counts': empty_counts,
            'total': 0,
            'items': [],
            'empty_hint': '请输入关键词以检索政策库、关注台账、问答记录与主体画像',
        }

    kw_low = kw.lower()
    like_pat = f'%{kw}%'
    pol_status_filter = (policy_status or '').strip() or None

    all_hits: list[dict[str, Any]] = []

    # 1. 全局共享政策库
    pol_q = session.query(Policy).filter(
        or_(
            Policy.title.ilike(like_pat),
            Policy.document_no.ilike(like_pat),
            Policy.issuer.ilike(like_pat),
            Policy.policy_type.ilike(like_pat),
            Policy.region_name.ilike(like_pat),
        )
    )
    if pol_status_filter:
        pol_q = pol_q.filter(Policy.status == pol_status_filter)
    for pol in pol_q.all():
        score, field_lbl = _score_hit(
            kw_low,
            pol.title or '',
            [
                ('文号', pol.document_no or ''),
                ('发文机关', pol.issuer or ''),
                ('政策类型', pol.policy_type or ''),
                ('地区', pol.region_name or ''),
            ],
        )
        if score <= 0:
            continue
        is_link_only = pol.content_status == 'link_only'
        pol_st = (pol.status or 'active').strip() or 'active'
        snippet_parts = [p for p in (pol.issuer, pol.document_no, pol.policy_type, pol.region_name) if p]
        tags = [t for t in (pol.region_name, pol.policy_type) if t]
        dt = pol.published_at or pol.updated_at or pol.created_at
        all_hits.append({
            'category': 'policy',
            'category_label': _CATEGORY_LABELS['policy'],
            'title': pol.title,
            'snippet': ' · '.join(snippet_parts) or (LINK_ONLY_LABEL if is_link_only else '点击查看政策原文与解读'),
            'matched_field': field_lbl,
            'status': pol_st,
            'status_label': _POLICY_STATUS_LABELS.get(pol_st, pol_st),
            'body_status_label': LINK_ONLY_LABEL if is_link_only else None,
            'region_name': pol.region_name,
            'date_label': _date_label(dt),
            'link_path': f'/policies/{pol.policy_id}',
            'relevance_score': score,
            'tags': tags,
            '_ts': _to_timestamp(dt),
            '_key': pol.title or '',
        })

    # 2. 租户隔离关注台账
    wl_q = (
        session.query(WatchlistItem, Policy)
        .join(Policy, Policy.policy_id == WatchlistItem.policy_id)
        .join(Enterprise, Enterprise.id == WatchlistItem.enterprise_id)
        .filter(
            WatchlistItem.tenant_id == tid,
            Enterprise.tenant_id == tid,
            Enterprise.archived_at.is_(None),
            or_(
                Policy.title.ilike(like_pat),
                Policy.document_no.ilike(like_pat),
                WatchlistItem.owner.ilike(like_pat),
                WatchlistItem.note.ilike(like_pat),
            ),
        )
    )
    if pol_status_filter:
        wl_q = wl_q.filter(Policy.status == pol_status_filter)
    for item, pol in wl_q.all():
        score, field_lbl = _score_hit(
            kw_low,
            pol.title or '',
            [
                ('文号', pol.document_no or ''),
                ('负责人', item.owner or ''),
                ('备注', item.note or ''),
            ],
        )
        if score <= 0:
            continue
        wl_st = (item.status or 'evaluating').strip() or 'evaluating'
        dt = item.updated_at or item.created_at
        snippet = _make_snippet(item.note, kw) if item.note and kw_low in item.note.lower() else (
            f'负责人：{item.owner}' if item.owner else (pol.document_no or '关注台账跟进事项')
        )
        all_hits.append({
            'category': 'watchlist',
            'category_label': _CATEGORY_LABELS['watchlist'],
            'title': pol.title,
            'snippet': snippet,
            'matched_field': field_lbl,
            'status': wl_st,
            'status_label': _WATCHLIST_STATUS_LABELS.get(wl_st, wl_st),
            'body_status_label': LINK_ONLY_LABEL if pol.content_status == 'link_only' else None,
            'region_name': pol.region_name,
            'date_label': _date_label(dt),
            'link_path': '/watchlist',
            'relevance_score': score,
            'tags': [t for t in (_WATCHLIST_STATUS_LABELS.get(wl_st), pol.region_name) if t],
            '_ts': _to_timestamp(dt),
            '_key': f'{pol.title}:{item.id}',
        })

    # 3. 租户隔离政策问答记录（仅当未限定政策状态时返回）
    if not pol_status_filter:
        qa_rows = (
            session.query(QaRecord)
            .filter(
                QaRecord.tenant_id == tid,
                or_(
                    QaRecord.question.ilike(like_pat),
                    QaRecord.answer.ilike(like_pat),
                ),
            )
            .all()
        )
        for rec in qa_rows:
            score, field_lbl = _score_hit(
                kw_low,
                rec.question or '',
                [('回答内容', rec.answer or '')],
            )
            if score <= 0:
                continue
            dt = rec.created_at
            all_hits.append({
                'category': 'qa',
                'category_label': _CATEGORY_LABELS['qa'],
                'title': _make_snippet(rec.question, kw, max_len=80),
                'snippet': _make_snippet(rec.answer, kw, max_len=120) or '点击前往政策问答查看完整记录',
                'matched_field': field_lbl,
                'status': 'refused' if rec.refused else 'answered',
                'status_label': '已拒答' if rec.refused else '已作答',
                'body_status_label': None,
                'region_name': None,
                'date_label': _date_label(dt),
                'link_path': '/qa',
                'relevance_score': score,
                'tags': ['已拒答' if rec.refused else '原文引用'],
                '_ts': _to_timestamp(dt),
                '_key': f'{rec.question}:{rec.id}',
            })

    # 4. 租户隔离未归档主体画像（同步联查科研团队公开字段）
    if not pol_status_filter:
        ent_rows = (
            session.query(Enterprise, EnterpriseProfile)
            .outerjoin(
                EnterpriseProfile,
                (EnterpriseProfile.enterprise_id == Enterprise.id)
                & (EnterpriseProfile.tenant_id == tid),
            )
            .filter(
                Enterprise.tenant_id == tid,
                Enterprise.archived_at.is_(None),
            )
            .all()
        )
        for ent, prof in ent_rows:
            is_research = (ent.subject_type or 'enterprise') == 'research_team'
            rm = prof.research_meta if (prof is not None and isinstance(prof.research_meta, dict)) else {}
            secondary_fields: list[tuple[str, str]] = []
            if rm:
                inst = str(rm.get('institution') or '').strip()
                leader = str(rm.get('leader_name') or '').strip()
                r_fields = (
                    ' '.join(str(x).strip() for x in rm['research_fields'] if str(x).strip())
                    if isinstance(rm.get('research_fields'), list)
                    else ''
                )
                collabs = (
                    ' '.join(str(x).strip() for x in rm['collab_enterprises'] if str(x).strip())
                    if isinstance(rm.get('collab_enterprises'), list)
                    else ''
                )
                if inst:
                    secondary_fields.append(('依托机构', inst))
                if leader:
                    secondary_fields.append(('团队带头人', leader))
                if r_fields:
                    secondary_fields.append(('研究方向', r_fields))
                if collabs:
                    secondary_fields.append(('协同企业', collabs))
            score, field_lbl = _score_hit(kw_low, ent.name or '', secondary_fields)
            if score <= 0:
                continue
            dt = ent.updated_at or ent.created_at
            st_lbl = '已确认' if ent.profile_status == 'confirmed' else '草稿'
            if is_research:
                base_snip = '高校科研团队 · 当前激活画像' if ent.is_active else '高校科研团队 · 未归档主体画像'
                extra_parts: list[str] = []
                leader_val = str(rm.get('leader_name') or '').strip()
                if leader_val:
                    extra_parts.append(f'带头人：{leader_val}')
                if isinstance(rm.get('research_fields'), list):
                    top_fields = [str(x).strip() for x in rm['research_fields'][:3] if str(x).strip()]
                    if top_fields:
                        extra_parts.append(f'研究方向：{"、".join(top_fields)}')
                if isinstance(rm.get('collab_enterprises'), list):
                    top_collabs = [str(x).strip() for x in rm['collab_enterprises'][:2] if str(x).strip()]
                    if top_collabs and field_lbl == '协同企业':
                        extra_parts.append(f'协同企业：{"、".join(top_collabs)}')
                snippet = f'{base_snip} · {" · ".join(extra_parts)}' if extra_parts else f'{base_snip} · 点击查看或切换'
            else:
                snippet = '当前激活画像 · 点击查看或切换' if ent.is_active else '未归档主体画像 · 点击管理'
            all_hits.append({
                'category': 'enterprise',
                'category_label': _CATEGORY_LABELS['enterprise'],
                'title': ent.name,
                'snippet': snippet,
                'matched_field': field_lbl,
                'status': ent.profile_status or 'draft',
                'status_label': st_lbl,
                'body_status_label': None,
                'region_name': None,
                'date_label': _date_label(dt),
                'link_path': '/enterprises',
                'relevance_score': score,
                'tags': (['科研团队'] if is_research else ['企业']) + [st_lbl] + (['当前激活'] if ent.is_active else []),
                '_ts': _to_timestamp(dt),
                '_key': ent.name or '',
            })

    counts = {c: 0 for c in VALID_SEARCH_CATEGORIES}
    for hit in all_hits:
        counts['all'] += 1
        counts[hit['category']] += 1

    filtered = all_hits if cat == 'all' else [h for h in all_hits if h['category'] == cat]

    if sort_mode == 'time_desc':
        filtered.sort(key=lambda h: (
            -(h['_ts'] if h['_ts'] is not None else -1.0),
            -h['relevance_score'],
            _DOMAIN_RANK.get(h['category'], 9),
            h['_key'],
        ))
    elif sort_mode == 'time_asc':
        filtered.sort(key=lambda h: (
            h['_ts'] if h['_ts'] is not None else float('inf'),
            -h['relevance_score'],
            _DOMAIN_RANK.get(h['category'], 9),
            h['_key'],
        ))
    else:
        filtered.sort(key=lambda h: (
            -h['relevance_score'],
            -(h['_ts'] if h['_ts'] is not None else -1.0),
            _DOMAIN_RANK.get(h['category'], 9),
            h['_key'],
        ))

    total = len(filtered)
    start = (page - 1) * page_size
    page_items = [
        {k: v for k, v in it.items() if not k.startswith('_')}
        for it in filtered[start:start + page_size]
    ]
    return {
        'query': kw,
        'category': cat,
        'sort_by': sort_mode,
        'counts': counts,
        'total': total,
        'items': page_items,
        'empty_hint': None if total > 0 else '未找到匹配结果，可尝试缩短关键词或切换分类',
    }
