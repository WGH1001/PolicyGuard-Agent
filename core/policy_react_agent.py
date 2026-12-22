# -*- coding: utf-8 -*-
"""C9.13 · 政策问答轻量 ReAct 工具代理（5 个租户隔离确定性工具 + 可控规划循环 + 推荐追问）。

铁律：
1. 严禁多线程共享 SQLAlchemy Session：DB 类工具在主线程复用当前 session 顺序执行，
   仅无 DB 依赖的 web_search_gov 允许设超时独立执行；
2. 所有工具首参均为登录态 tenant_id，返回观察文本经 privacy_sanitizer 脱敏并限 <= 1200 字，
   轨迹预览限 <= 240 字，严禁透出 clause_id / policy_id / 物理路径 / 裸区划码 / 裸行业码；
3. web_search_gov 仅保留服务可用性、单问最多 10 次与同词去重防打转安全网，
   支持模型自主按需跨轮次换词补搜；离线或未配置时优雅返回「当前环境未开启公网政策检索」，
   严禁将网页摘要伪造为 clause_id 引文；
4. 规划轮次与流式取消事件 cancel_event 实时联动，规划异常或非法 JSON 优雅降级绝不 500；
5. 库模块静默运行，零标准输出。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import dataclass, field
import json
import re
import threading
import time
from typing import Any, Callable, Iterator, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from backend.models import (
    Enterprise,
    EnterpriseProfile,
    Industry,
    Policy,
    PolicyClause,
    PolicyFile,
    QaAttachment,
    Region,
)
from backend.services.enterprise import EnterpriseServiceError
from backend.services.llm_usage import attach_llm_usage_hook, record_usage_fallback
from backend.services.matching import query_matches
from backend.services.policy_discovery_agent import (
    _resolve_search_provider,
    fetch_search_proxy_results,
)
from backend.services.self_check import get_self_check
from core.policy_retriever import (
    ClauseCandidate,
    RetrievedEvidence,
    retrieve_policy_clauses,
    tokenize_zh_policy,
)
from core.privacy_sanitizer import sanitize_chat_messages, sanitize_text

MAX_REACT_ROUNDS = 12
MAX_TOOLS_PER_ROUND = 5
WEB_SEARCH_MAX_CALLS_PER_QUESTION = 10
TOOL_OBSERVATION_MAX_CHARS = 1200
STEP_PREVIEW_MAX_CHARS = 240
WEB_SEARCH_TIMEOUT_SECONDS = 15.0

TOOL_LABELS: dict[str, str] = {
    'search_policy_clauses': '检索政策原文条款',
    'get_match_breakdown': '查询企业匹配拆解',
    'get_self_check_status': '查询适用条件自评',
    'search_qa_attachments': '检索本次补充附件',
    'web_search_gov': '检索官方公网动态',
}

_POLICY_STATUS_ZH: dict[str, str] = {
    'active': '现行有效',
    'closed': '已截止',
    'expired': '已过期',
    'superseded': '已被替代',
    'revoked': '已废止',
    'repealed': '已废止',
    'revised': '已修订',
}

_RELEVANCE_ZH: dict[str, str] = {
    'strong': '强相关',
    'possible': '可能相关',
    'low': '低相关',
}

_BREAKDOWN_DIM_ZH: dict[str, str] = {
    'region': '地区匹配',
    'industry': '行业匹配',
    'policy_type': '政策类型',
    'keywords': '关键词命中',
    'timeliness': '申报时效',
}

_EXTERNAL_WEB_INTENT_RE = re.compile(
    r'最新|今年新发|近期发布|刚发布|新出台|库外|外部|网上|公网|官方动态|最新通知|最新政策|有没有新'
)
_HISTORY_SUMMARY_FASTPATH_RE = re.compile(
    r'^(?:请|麻烦|帮我|帮忙)?(?:总结|概括|归纳|整理|提炼|精简|改写|润色|翻译|列出|回顾|复述).{0,20}'
    r'(?:刚才|上面|上一条|上文|前面|历史|对话|回答|内容|要点)|'
    r'^(?:把|将)(?:刚才|上面|上一条|上文|前面|这(?:个|条)).{0,20}'
    r'(?:总结|概括|改写|精简|简洁|润色|整理|换种说法)'
)
_SANDBOX_CLOSE_RE = re.compile(r'</\s*qa_attachment_sandbox\s*>', re.IGNORECASE)
_JSON_FENCE_RE = re.compile(r'```(?:json)?\s*([\s\S]*?)```', re.IGNORECASE)
_INTERNAL_ID_HINT_RE = re.compile(
    r'\b(?:POL-[A-Za-z0-9_-]+|CL-[A-Za-z0-9_-]+|FILE-[A-Za-z0-9_-]+|GOLD-[A-Za-z0-9_-]+|'
    r'[A-Z]\d{2}|[0-9]{6})\b|https?://',
)
_WEB_SEARCH_UNAVAILABLE_MSG = '当前环境未开启公网政策检索'


def _policy_status_zh(status: Optional[str]) -> str:
    key = (status or 'active').strip().lower()
    return _POLICY_STATUS_ZH.get(key, '现行有效')


def _clip_sanitized(text: str, max_chars: int) -> str:
    clean, _ = sanitize_text(text or '')
    clean = _SANDBOX_CLOSE_RE.sub('&lt;/qa_attachment_sandbox&gt;', clean).strip()
    if len(clean) <= max_chars:
        return clean
    return clean[: max(20, max_chars - 1)].rstrip() + '…'


def _make_preview(text: str) -> str:
    collapsed = re.sub(r'\s+', ' ', (text or '').strip())
    return _clip_sanitized(collapsed, STEP_PREVIEW_MAX_CHARS)


def has_external_web_intent(question: str) -> bool:
    """判断用户问题是否显式涉及库外/最新公网动态政策。"""
    return bool(_EXTERNAL_WEB_INTENT_RE.search((question or '').strip()))


def is_history_rewrite_question(question: str, *, has_history: bool = False) -> bool:
    """判断是否为纯历史对话整理/总结/改写类提问（走 0 工具快速通道）。"""
    q = (question or '').strip()
    if not q:
        return False
    if _HISTORY_SUMMARY_FASTPATH_RE.search(q):
        if has_history or any(k in q for k in ('刚才', '上一条', '上文', '前面', '历史', '上面')):
            return True
    return False


def should_run_react(
    *,
    question: str,
    question_type: str,
    has_history: bool,
    enable_react: Optional[bool],
    llm_client: Any,
    is_real_gateway: bool,
) -> bool:
    """判定本次问答是否运行 ReAct 规划循环（严守快速通道与 Mock LLM 零回归兼容）。"""
    if enable_react is False:
        return False
    if question_type == 'greeting_guide':
        return False
    if is_history_rewrite_question(question, has_history=has_history):
        return False
    if enable_react is True:
        return True
    # enable_react is None（默认）：仅真实网关或显式声明 supports_react_planning=True 时启用
    if is_real_gateway:
        return True
    return bool(getattr(llm_client, 'supports_react_planning', False) is True)


@dataclass
class PolicyToolContext:
    """单次 ReAct 问答工具执行上下文（仅在单线程主循环复用 session）。"""
    session: Session
    tenant_id: int
    question: str
    question_type: str
    target_policy: Optional[Policy] = None
    ent: Optional[Enterprise] = None
    prof: Optional[EnterpriseProfile] = None
    attachments: list[QaAttachment] = field(default_factory=list)
    actor: Optional[dict[str, Any]] = None
    embedding_client: Any = None
    web_search_enabled: bool = True
    web_search_fn: Optional[Callable[..., tuple[list[dict[str, str]], Optional[str]]]] = None
    collected_evidence: dict[str, RetrievedEvidence] = field(default_factory=dict)
    collected_pol_map: dict[str, Policy] = field(default_factory=dict)
    scope_policy_ids: list[str] = field(default_factory=list)
    cross_policy_fallback: bool = False
    web_search_used: int = 0
    seen_web_queries: set[str] = field(default_factory=set)
    matched_doc_nos: list[str] = field(default_factory=list)
    match_gaps: list[str] = field(default_factory=list)
    self_check_gaps: list[str] = field(default_factory=list)


def _load_candidates_for_policy_rows(
    session: Session,
    policies: list[Policy],
) -> tuple[list[ClauseCandidate], dict[str, Policy]]:
    pol_map = {
        p.policy_id: p
        for p in policies
        if p.content_status == 'full_text' and bool(p.auto_interpretation_enabled)
    }
    if not pol_map:
        return [], {}
    allowed_ids = list(pol_map.keys())
    file_urls = {
        r[0]: r[1]
        for r in session.query(PolicyFile.file_id, PolicyFile.source_url)
        .filter(PolicyFile.policy_id.in_(allowed_ids))
        .all()
    }
    clauses = (
        session.query(PolicyClause)
        .filter(PolicyClause.policy_id.in_(allowed_ids))
        .order_by(PolicyClause.policy_id.asc(), PolicyClause.seq.asc())
        .all()
    )
    candidates: list[ClauseCandidate] = []
    for cl in clauses:
        pol = pol_map.get(cl.policy_id)
        if pol is None:
            continue
        candidates.append(ClauseCandidate(
            clause_id=cl.clause_id,
            policy_id=pol.policy_id,
            policy_title=pol.title,
            policy_status=(pol.status or 'active').strip() or 'active',
            document_no=pol.document_no or '',
            clause_no=cl.clause_no or f'原文段 {cl.seq}',
            seq=int(cl.seq),
            char_start=int(cl.char_start),
            char_end=int(cl.char_end),
            text=cl.text,
            source_url=file_urls.get(cl.file_id) or pol.source_url,
            page_no=cl.page_no,
        ))
    return candidates, pol_map


def _resolve_region_name(session: Session, region_code: Optional[str]) -> str:
    code = (region_code or '').strip()
    if not code:
        return '未标注地区'
    row = session.get(Region, code)
    if row is not None and (row.region_name or '').strip():
        return row.region_name.strip()
    return '未标注地区'


def _resolve_industry_name(session: Session, industry_code: Optional[str]) -> str:
    code = (industry_code or '').strip()
    if not code:
        return '未标注行业'
    row = session.get(Industry, code)
    if row is not None and (row.industry_name or '').strip():
        return row.industry_name.strip()
    return '未标注行业'


# ── 五个租户隔离确定性工具 ─────────────────────────────────────────────────────

def tool_search_policy_clauses(
    tenant_id: int,
    ctx: PolicyToolContext,
    args: dict[str, Any],
) -> tuple[bool, str, str]:
    """工具 1：检索政策库 full_text 原文条款（严禁纳入 link_only，不透出 clause_id / policy_id）。"""
    _ = int(tenant_id)
    query_txt = str(args.get('query') or ctx.question or '').strip()
    if not query_txt:
        return True, '缺少有效检索关键词', '未提供有效检索关键词，请补充具体政策主题或条款要点。'

    region_filter = str(args.get('region') or '').strip()
    policy_type_filter = str(args.get('policy_type') or '').strip()
    doc_no_filter = str(args.get('document_no') or '').strip()
    try:
        top_k = max(1, min(8, int(args.get('top_k') or 6)))
    except (TypeError, ValueError):
        top_k = 6

    base_q = ctx.session.query(Policy).filter(
        Policy.content_status == 'full_text',
        Policy.auto_interpretation_enabled.is_(True),
    )

    scoped_policies: list[Policy] = []
    # 单政策会话且未显式指定跨政策过滤条件时，优先在本政策及关联版本内检索
    if ctx.target_policy is not None and not region_filter and not policy_type_filter and not doc_no_filter:
        related_conds = [
            Policy.policy_id == ctx.target_policy.policy_id,
            Policy.revision_of == ctx.target_policy.policy_id,
            Policy.supersedes == ctx.target_policy.policy_id,
        ]
        if ctx.target_policy.revision_of:
            related_conds.append(Policy.policy_id == ctx.target_policy.revision_of)
        if ctx.target_policy.supersedes:
            related_conds.append(Policy.policy_id == ctx.target_policy.supersedes)
        scoped_policies = base_q.filter(or_(*related_conds)).all()
    else:
        q = base_q
        if region_filter:
            q = q.filter(or_(Policy.region_name.contains(region_filter), Policy.region_code == '000000'))
        if policy_type_filter:
            q = q.filter(Policy.policy_type.contains(policy_type_filter))
        if doc_no_filter:
            q = q.filter(Policy.document_no.contains(doc_no_filter))
        scoped_policies = q.all()
        if not scoped_policies:
            scoped_policies = base_q.all()

    cands, pol_map = _load_candidates_for_policy_rows(ctx.session, scoped_policies)
    hits = retrieve_policy_clauses(
        query_txt,
        cands,
        top_k=top_k,
        embedding_client=ctx.embedding_client,
    )

    # 单政策未命中时自动跨全库 full_text 补检
    if not hits and ctx.target_policy is not None:
        all_policies = base_q.all()
        all_cands, all_pol_map = _load_candidates_for_policy_rows(ctx.session, all_policies)
        hits = retrieve_policy_clauses(
            query_txt,
            all_cands,
            top_k=top_k,
            embedding_client=ctx.embedding_client,
        )
        if hits:
            pol_map = all_pol_map
            if any(ev.candidate.policy_id != ctx.target_policy.policy_id for ev in hits):
                ctx.cross_policy_fallback = True

    if not hits:
        return True, '未在政策库中直接命中相关条款', f'检索词「{query_txt[:40]}」在现行全文政策库中未直接命中条款。'

    lines: list[str] = []
    for idx, ev in enumerate(hits, start=1):
        cand = ev.candidate
        prev = ctx.collected_evidence.get(cand.clause_id)
        if prev is None or ev.score > prev.score:
            ctx.collected_evidence[cand.clause_id] = ev
        if cand.policy_id in pol_map:
            ctx.collected_pol_map[cand.policy_id] = pol_map[cand.policy_id]
        if cand.policy_id not in ctx.scope_policy_ids:
            ctx.scope_policy_ids.append(cand.policy_id)
        if cand.document_no and cand.document_no not in ctx.matched_doc_nos:
            ctx.matched_doc_nos.append(cand.document_no)

        doc_part = f'（文号：{cand.document_no}）' if cand.document_no else ''
        status_zh = _policy_status_zh(cand.policy_status)
        snippet = re.sub(r'\s+', ' ', (cand.text or '').strip())[:180]
        lines.append(
            f'{idx}. 《{cand.policy_title}》{doc_part}［{status_zh}］ {cand.clause_no}：{snippet}'
        )

    obs = _clip_sanitized('\n'.join(lines), TOOL_OBSERVATION_MAX_CHARS)
    summary = f'命中 {len(hits)} 条政策原文条款'
    return True, summary, obs


def tool_get_match_breakdown(
    tenant_id: int,
    ctx: PolicyToolContext,
    args: dict[str, Any],
) -> tuple[bool, str, str]:
    """工具 2：查询当前企业激活画像的政策匹配拆解与差距项（中文地区/行业名，禁裸编码）。"""
    tid = int(tenant_id)
    if ctx.ent is None or ctx.prof is None or (ctx.ent.profile_status or 'draft') != 'confirmed':
        msg = '当前租户尚未配置或确认激活企业画像，暂无法计算企业维度匹配分拆解；可先按政策通用条件分析。'
        return True, '尚未确认企业画像，按通用口径分析', msg

    keyword = str(args.get('keyword') or args.get('policy_title') or '').strip()
    try:
        res = query_matches(
            ctx.session,
            tid,
            profile_id=int(ctx.ent.id),
            include_closed=False,
        )
    except EnterpriseServiceError:
        msg = '当前企业画像暂未满足政策匹配计算条件，已按政策通用口径继续解答。'
        return True, '画像暂不可用于匹配计算', msg

    prof_info = res.get('profile') or {}
    subject_type = str(
        prof_info.get('subject_type')
        or (getattr(ctx.ent, 'subject_type', None) if ctx.ent is not None else None)
        or 'enterprise'
    ).strip().lower()
    reg_name = (prof_info.get('region_name') or '').strip() or _resolve_region_name(ctx.session, ctx.prof.region_code)
    ind_name = (prof_info.get('industry_name') or '').strip() or _resolve_industry_name(ctx.session, ctx.prof.industry_code)
    scale_name = (prof_info.get('scale') or ctx.prof.scale or '未标注规模').strip()
    quals = '、'.join(prof_info.get('qualifications') or []) or '暂无登记资质'

    items: list[dict[str, Any]] = list(res.get('items') or [])
    selected: list[dict[str, Any]] = []
    if ctx.target_policy is not None:
        selected = [it for it in items if it.get('policy_id') == ctx.target_policy.policy_id]
        if not selected:
            try:
                res_all = query_matches(
                    ctx.session,
                    tid,
                    profile_id=int(ctx.ent.id),
                    include_closed=True,
                )
                selected = [
                    it for it in (res_all.get('items') or [])
                    if it.get('policy_id') == ctx.target_policy.policy_id
                ]
            except EnterpriseServiceError:
                selected = []
    if not selected and keyword:
        kw_low = keyword.lower()
        selected = [
            it for it in items
            if kw_low in str(it.get('title') or '').lower()
            or kw_low in str(it.get('document_no') or '').lower()
        ][:5]
    if not selected:
        selected = items[:5]

    if subject_type == 'research_team':
        rmeta = prof_info.get('research_meta') if isinstance(prof_info.get('research_meta'), dict) else (
            ctx.prof.research_meta if isinstance(ctx.prof.research_meta, dict) else {}
        )
        inst = str(rmeta.get('institution') or (ctx.ent.name if ctx.ent else '') or '未标注依托机构').strip()
        fields = '、'.join(str(x).strip() for x in (rmeta.get('research_fields') or []) if str(x).strip()) or '未标注'
        collabs = '、'.join(str(x).strip() for x in (rmeta.get('collab_enterprises') or []) if str(x).strip()) or '暂无登记'
        sec_labels: list[str] = []
        for raw_rc in (rmeta.get('secondary_regions') or []):
            rc = str(raw_rc or '').strip()
            if not rc:
                continue
            r_nm = _resolve_region_name(ctx.session, rc)
            if r_nm and r_nm != '未标注地区' and r_nm not in sec_labels:
                sec_labels.append(r_nm)
        sec_txt = '、'.join(sec_labels) or '无'
        header = (
            f'高校/科研团队画像摘要：依托机构={inst}，主地区={reg_name}，协同地区={sec_txt}，'
            f'所属领域={ind_name}，研究方向={fields}，产学研协同企业={collabs}。'
        )
    else:
        header = (
            f'企业画像摘要：地区={reg_name}，行业={ind_name}，规模={scale_name}，已有资质={quals}。'
        )

    if not selected:
        obs = _clip_sanitized(
            header + '\n当前匹配结果中暂无直接入围政策，可能受适用主体/地区/行业硬过滤或申报窗口关闭影响。',
            TOOL_OBSERVATION_MAX_CHARS,
        )
        return True, '已核查政策匹配拆解（暂无直接入围项）', obs

    lines = [header, '匹配拆解明细：']
    for idx, it in enumerate(selected[:5], start=1):
        rel_zh = _RELEVANCE_ZH.get(str(it.get('relevance') or ''), '相关')
        score_str = str(it.get('score') or '0')
        bd = it.get('score_breakdown') or {}
        dim_parts: list[str] = []
        gap_dims: list[str] = []
        for dim_k, dim_zh in _BREAKDOWN_DIM_ZH.items():
            raw_v = bd.get(dim_k)
            val_str = str(raw_v) if raw_v is not None else '0'
            dim_parts.append(f'{dim_zh}:{val_str}')
            try:
                if float(val_str) <= 0:
                    gap_dims.append(dim_zh)
            except ValueError:
                pass
        reasons = '；'.join(str(r) for r in (it.get('match_reasons') or [])[:5])
        mode_hint = str(it.get('application_mode_hint') or '').strip()
        mode_txt = f'；申报方式：{mode_hint}' if mode_hint and mode_hint not in reasons else ''
        gap_txt = f'；主要待补强维度：{"、".join(gap_dims)}' if gap_dims else ''
        for g in gap_dims:
            if g not in ctx.match_gaps:
                ctx.match_gaps.append(g)
        lines.append(
            f'{idx}. 《{it.get("title") or "未命名政策"}》［{rel_zh}，综合分 {score_str}］'
            f'（{"，".join(dim_parts)}）'
            + (f'；匹配依据：{reasons}' if reasons else '')
            + mode_txt
            + gap_txt
        )

    obs = _clip_sanitized('\n'.join(lines), TOOL_OBSERVATION_MAX_CHARS)
    summary_subject = '科研团队' if subject_type == 'research_team' else '企业'
    summary = f'已拆解 {len(selected[:5])} 项{summary_subject}政策匹配得分与差距'
    return True, summary, obs


def tool_get_self_check_status(
    tenant_id: int,
    ctx: PolicyToolContext,
    args: dict[str, Any],
) -> tuple[bool, str, str]:
    """工具 3：查询单一 full_text 政策的适用条件自评统计与缺口项（禁透出 gold_id / policy_id）。"""
    tid = int(tenant_id)
    target: Optional[Policy] = ctx.target_policy
    if target is None:
        title_hint = str(args.get('policy_title') or '').strip()
        if title_hint:
            matches = (
                ctx.session.query(Policy)
                .filter(
                    Policy.content_status == 'full_text',
                    Policy.auto_interpretation_enabled.is_(True),
                    Policy.title.contains(title_hint),
                )
                .limit(2)
                .all()
            )
            if len(matches) == 1:
                target = matches[0]
        elif len(ctx.collected_pol_map) == 1:
            target = next(iter(ctx.collected_pol_map.values()))

    if target is None:
        msg = '当前未锁定单一全文政策，暂无法读取指定政策的适用条件自评清单；可在会话中指定具体政策后查询。'
        return True, '未锁定单一政策，暂跳过自评清单查询', msg

    if target.content_status != 'full_text' or not bool(target.auto_interpretation_enabled):
        msg = f'《{target.title}》为正文待补充（仅外链）政策，暂无结构化适用条件自评清单。'
        return True, '仅外链政策无自评清单', msg

    try:
        sc = get_self_check(
            ctx.session,
            tid,
            target.policy_id,
            profile_id=(int(ctx.ent.id) if ctx.ent is not None else None),
        )
    except EnterpriseServiceError:
        msg = f'当前尚未确认企业画像，暂无法读取《{target.title}》的企业专属自评记录；建议先确认企业画像后再开展自评。'
        return True, '未确认企业画像，暂无自评记录', msg

    if not sc.get('has_conditions'):
        msg = f'《{target.title}》暂无结构化适用条件清单，可结合原文条款或五段解读核对。'
        return True, '该政策暂无结构化适用条件', msg

    items = list(sc.get('items') or [])
    yes_cnt = sum(1 for it in items if it.get('answer') == 'yes')
    no_items = list(sc.get('no_items') or [])
    unc_items = list(sc.get('uncertain_items') or [])
    unanswered_cnt = max(0, len(items) - yes_cnt - len(no_items) - len(unc_items))

    lines = [
        f'《{target.title}》适用条件自评汇总：共 {len(items)} 项条件，'
        f'已选「是」{yes_cnt} 项、「否」{len(no_items)} 项、「不确定」{len(unc_items)} 项、未勾选 {unanswered_cnt} 项。'
    ]
    if no_items:
        lines.append('标记为「否」的缺口条件：')
        for idx, ni in enumerate(no_items[:5], start=1):
            loc = ni.get('clause_no') or ni.get('article_locator') or f'条件 {idx}'
            q_snip = re.sub(r'\s+', ' ', str(ni.get('quote') or '').strip())[:100]
            lines.append(f'- {loc}：{q_snip}')
            if q_snip and q_snip[:24] not in ctx.self_check_gaps:
                ctx.self_check_gaps.append(q_snip[:24])
    if unc_items:
        lines.append('标记为「不确定」的待核实条件：')
        for idx, ui in enumerate(unc_items[:5], start=1):
            loc = ui.get('clause_no') or ui.get('article_locator') or f'条件 {idx}'
            q_snip = re.sub(r'\s+', ' ', str(ui.get('quote') or '').strip())[:100]
            lines.append(f'- {loc}：{q_snip}')
            if q_snip and q_snip[:24] not in ctx.self_check_gaps:
                ctx.self_check_gaps.append(q_snip[:24])

    obs = _clip_sanitized('\n'.join(lines), TOOL_OBSERVATION_MAX_CHARS)
    summary = f'共 {len(items)} 项条件（是 {yes_cnt} / 否 {len(no_items)} / 不确定 {len(unc_items)}）'
    return True, summary, obs


def tool_search_qa_attachments(
    tenant_id: int,
    ctx: PolicyToolContext,
    args: dict[str, Any],
) -> tuple[bool, str, str]:
    """工具 4：仅在本次请求已通过租户校验的附件列表中定位最相关脱敏片段。"""
    tid = int(tenant_id)
    valid_atts = [a for a in (ctx.attachments or []) if int(a.tenant_id) == tid]
    if not valid_atts:
        return True, '当前提问未附带补充材料', '当前提问未附带补充材料'

    query_txt = str(args.get('query') or ctx.question or '').strip()
    q_tokens = set(tokenize_zh_policy(query_txt))
    scored_chunks: list[tuple[int, int, str, str]] = []

    for att in valid_atts:
        safe_fn = (att.filename or '补充材料').replace('"', "'").replace('<', '').replace('>', '')
        raw_body = (att.extracted_text or '').strip()
        if not raw_body:
            continue
        paragraphs = [p.strip() for p in re.split(r'\n{2,}|\r\n\r\n|\n', raw_body) if p.strip()]
        if not paragraphs:
            paragraphs = [raw_body]
        for idx, para in enumerate(paragraphs):
            clean_para, _ = sanitize_text(para)
            clean_para = _SANDBOX_CLOSE_RE.sub('&lt;/qa_attachment_sandbox&gt;', clean_para)
            p_toks = set(tokenize_zh_policy(clean_para))
            overlap = len(q_tokens & p_toks) if q_tokens else 0
            scored_chunks.append((overlap, -idx, safe_fn, clean_para[:320]))

    if not scored_chunks:
        return True, '补充材料暂无可检索正文', '补充材料中暂无可检索的文本片段。'

    scored_chunks.sort(key=lambda x: (-x[0], -x[1]))
    picked = scored_chunks[:4]
    lines: list[str] = ['从本次补充材料中定位到以下参考片段（仅作辅助分析，严禁伪造为政策库引文）：']
    for idx, (_sc, _neg_i, fn, snippet) in enumerate(picked, start=1):
        lines.append(f'{idx}. [{fn}] {snippet}')

    obs = _clip_sanitized('\n'.join(lines), TOOL_OBSERVATION_MAX_CHARS)
    summary = f'在 {len(valid_atts)} 份补充材料中定位到 {len(picked)} 处相关片段'
    return True, summary, obs


def _is_search_provider_ready() -> bool:
    """检查服务端搜索引擎是否满足可用条件（searxng 需 endpoint 非空；商业引擎需 api_key 非空）。"""
    provider, endpoint, api_key = _resolve_search_provider()
    if provider is None:
        return False
    if provider == 'searxng':
        return bool(endpoint)
    if provider in ('bocha', 'zhipu', 'qianfan'):
        return bool(api_key)
    return False


def tool_web_search_gov(
    tenant_id: int,
    ctx: PolicyToolContext,
    args: dict[str, Any],
) -> tuple[bool, str, str]:
    """工具 5：按需查询官方/科研公网公开动态摘要（支持自主换词补搜 + 去重护栏 + 超时隔离 + 禁伪造引文）。"""
    _ = int(tenant_id)
    if not ctx.web_search_enabled or not _is_search_provider_ready():
        return False, _WEB_SEARCH_UNAVAILABLE_MSG, _WEB_SEARCH_UNAVAILABLE_MSG
    if ctx.web_search_used >= WEB_SEARCH_MAX_CALLS_PER_QUESTION:
        msg = f'单次问答公网检索已达上限（{WEB_SEARCH_MAX_CALLS_PER_QUESTION} 次），请基于已有证据作答'
        return False, msg, msg

    query_txt = str(args.get('query') or ctx.question or '').strip()[:80]
    if not query_txt:
        return False, _WEB_SEARCH_UNAVAILABLE_MSG, _WEB_SEARCH_UNAVAILABLE_MSG

    norm_query = ''.join(query_txt.lower().split())
    if norm_query in ctx.seen_web_queries:
        dup_msg = '该检索词本轮已检索过，请更换关键词或基于已有证据作答'
        return False, dup_msg, dup_msg

    ctx.seen_web_queries.add(norm_query)
    ctx.web_search_used += 1
    search_fn = ctx.web_search_fn or fetch_search_proxy_results

    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(search_fn, query_txt, limit=8)
    try:
        items, err = future.result(timeout=WEB_SEARCH_TIMEOUT_SECONDS)
    except FutureTimeoutError:
        executor.shutdown(wait=False, cancel_futures=True)
        return False, _WEB_SEARCH_UNAVAILABLE_MSG, _WEB_SEARCH_UNAVAILABLE_MSG
    except Exception:
        executor.shutdown(wait=False, cancel_futures=True)
        return False, _WEB_SEARCH_UNAVAILABLE_MSG, _WEB_SEARCH_UNAVAILABLE_MSG
    else:
        executor.shutdown(wait=False)

    if err:
        return False, _WEB_SEARCH_UNAVAILABLE_MSG, _WEB_SEARCH_UNAVAILABLE_MSG
    if not items:
        return True, '官方公网暂未检索到更多匹配条目', '官方政务公开渠道暂未检索到新增匹配条目，请以政策库内现行政策为准。'

    lines = ['【以下为官方政务/科研公开动态摘要，仅供参考，严禁将其伪造为政策库引文】']
    for idx, row in enumerate(items[:8], start=1):
        title = str(row.get('anchor_text') or '官方公开页面').strip()
        url = str(row.get('url') or '').strip()
        lines.append(f'{idx}. {title}（官方链接：{url}）')
    obs = _clip_sanitized('\n'.join(lines), TOOL_OBSERVATION_MAX_CHARS)
    return True, f'检索到 {len(items[:8])} 条官方公网公开动态', obs


_TOOL_REGISTRY: dict[str, Callable[[int, PolicyToolContext, dict[str, Any]], tuple[bool, str, str]]] = {
    'search_policy_clauses': tool_search_policy_clauses,
    'get_match_breakdown': tool_get_match_breakdown,
    'get_self_check_status': tool_get_self_check_status,
    'search_qa_attachments': tool_search_qa_attachments,
    'web_search_gov': tool_web_search_gov,
}


# ── ReAct 规划提示词与 JSON 解析 ───────────────────────────────────────────────

def _extract_planner_json(raw_text: str) -> Optional[dict[str, Any]]:
    text = (raw_text or '').strip()
    if not text:
        return None
    fence = _JSON_FENCE_RE.search(text)
    if fence:
        text = fence.group(1).strip()
    start = text.find('{')
    end = text.rfind('}')
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(text[start:end + 1])
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _parse_planner_decision(raw_text: str) -> tuple[str, list[tuple[str, dict[str, Any]]], list[str]]:
    """解析规划模型输出，返回 (mode='call'|'final'|'invalid', tools_list, suggested_questions)。"""
    obj = _extract_planner_json(raw_text)
    if obj is None:
        return 'invalid', [], []

    raw_sugs = obj.get('suggested_questions')
    sugs: list[str] = []
    if isinstance(raw_sugs, list):
        for s in raw_sugs:
            st = str(s or '').strip()
            if st:
                sugs.append(st)

    action = str(obj.get('action') or '').strip().lower()
    if action in ('final', 'answer', 'done', 'stop') or bool(obj.get('final')) or bool(obj.get('done')):
        return 'final', [], sugs

    parsed_tools: list[tuple[str, dict[str, Any]]] = []
    if isinstance(obj.get('tools'), list):
        for item in obj['tools']:
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or item.get('tool') or item.get('action') or '').strip()
            args = item.get('args') if isinstance(item.get('args'), dict) else {}
            if name in _TOOL_REGISTRY:
                parsed_tools.append((name, args))
    elif action in _TOOL_REGISTRY:
        args = obj.get('args') if isinstance(obj.get('args'), dict) else {}
        parsed_tools.append((action, args))
    else:
        single_name = str(obj.get('tool') or obj.get('name') or '').strip()
        if single_name in _TOOL_REGISTRY:
            args = obj.get('args') if isinstance(obj.get('args'), dict) else {}
            parsed_tools.append((single_name, args))

    if parsed_tools:
        return 'call', parsed_tools[:MAX_TOOLS_PER_ROUND], sugs
    return 'invalid', [], sugs


def _build_planner_messages(
    ctx: PolicyToolContext,
    *,
    prof_ctx: str,
    history: list[tuple[str, str]],
    scratchpad: list[str],
    round_no: int,
) -> list[dict[str, str]]:
    policy_scope = (
        f'已锁定政策：《{ctx.target_policy.title}》（状态：{_policy_status_zh(ctx.target_policy.status)}）'
        if ctx.target_policy is not None
        else '全库综合政策问答（未锁定单一政策）'
    )
    att_desc = (
        f'本次附带 {len(ctx.attachments)} 份补充材料：' + '、'.join(a.filename for a in ctx.attachments[:5])
        if ctx.attachments
        else '无补充材料'
    )
    web_hint = (
        '库内证据不足或需核实最新外部动态时，可自主决定调用 web_search_gov，支持跨轮次换词补搜'
        if (ctx.web_search_enabled and _is_search_provider_ready())
        else '当前环境未开启公网政策检索，请优先使用站内政策库与附件工具'
    )

    sys_prompt = (
        '你是「策衡」政策问答系统的工具规划调度器（不直接输出最终长回答）。\n'
        f'请根据用户问题和已有观察结果，决定下一步调用 1~{MAX_TOOLS_PER_ROUND} 个工具或立即结束收集（action="final"）。\n'
        '可用工具：\n'
        '1. search_policy_clauses: {"query": "关键词", "region": "可选地区中文", "policy_type": "可选类型", "document_no": "可选文号", "top_k": 6} — 检索政策库全文条款\n'
        '2. get_match_breakdown: {"keyword": "可选政策关键词"} — 查询当前企业激活画像的匹配得分与差距维度\n'
        '3. get_self_check_status: {"policy_title": "可选政策名称"} — 查询单一政策的适用条件自评统计与缺口\n'
        '4. search_qa_attachments: {"query": "关键词"} — 在本次上传的补充附件中定位相关片段\n'
        '5. web_search_gov: {"query": "关键词"} — 库内证据不足或需核实最新外部动态时自主按需联网补搜（支持跨轮次换词，严禁重复同词）\n'
        '输出格式（仅输出严格 JSON，不要额外文本）：\n'
        '- 调用工具：{"action": "call_tools", "thought": "简短中文理由", "tools": [{"name": "工具名", "args": {...}}]}\n'
        '- 证据已充分：{"action": "final", "thought": "证据已充分", "suggested_questions": ["追问1", "追问2"]}\n'
        f'约束：每轮最多 {MAX_TOOLS_PER_ROUND} 个工具，禁止重复调用相同工具与参数；最多 {MAX_REACT_ROUNDS} 轮思考，证据够用即立刻 final。'
    )

    user_lines = [
        f'当前轮次：第 {round_no}/{MAX_REACT_ROUNDS} 轮',
        f'当前会话范围：{policy_scope}',
        f'企业画像参考：{prof_ctx}',
        f'补充材料：{att_desc}',
        f'公网检索提示：{web_hint}',
        f'用户问题：{ctx.question}',
    ]
    if history:
        recent = history[-2:]
        hist_str = '\n'.join(f'Q: {q[:120]}\nA: {a[:160]}' for q, a in recent)
        user_lines.append(f'近期对话上下文：\n{hist_str}')
    if scratchpad:
        user_lines.append('已执行工具观察记录：\n' + '\n---\n'.join(scratchpad))
    else:
        user_lines.append('已执行工具观察记录：暂无')

    return [
        {'role': 'system', 'content': sys_prompt},
        {'role': 'user', 'content': '\n\n'.join(user_lines)},
    ]


def iter_policy_react_loop(
    client: Any,
    ctx: PolicyToolContext,
    *,
    prof_ctx: str,
    history: list[tuple[str, str]],
    model_name: Optional[str],
    cancel_event: Optional[threading.Event] = None,
) -> Iterator[dict[str, Any]]:
    """执行可控 ReAct 规划循环，逐步产出 step 事件并最终返回汇总结果。"""
    steps: list[dict[str, Any]] = []
    tool_notes: list[str] = []
    scratchpad: list[str] = []
    planner_suggestions: list[str] = []
    executed_keys: set[str] = set()
    planner_degraded = False
    cancelled = False

    target_id = ctx.target_policy.policy_id if ctx.target_policy is not None else 'multi_policy'
    uid = (ctx.actor or {}).get('uid')

    for round_no in range(1, MAX_REACT_ROUNDS + 1):
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break

        plan_msgs = _build_planner_messages(
            ctx,
            prof_ctx=prof_ctx,
            history=history,
            scratchpad=scratchpad,
            round_no=round_no,
        )
        sanitized_plan_msgs, _ = sanitize_chat_messages(plan_msgs)

        hook_attached = attach_llm_usage_hook(
            client,
            ctx.session,
            tenant_id=ctx.tenant_id,
            user_id=uid,
            module='qa',
            target_id=target_id,
        )
        try:
            plan_resp = client.chat(
                sanitized_plan_msgs,
                model_tier='flash',
                reasoning_effort='low',
                temperature=0.1,
            )
        except Exception:
            planner_degraded = True
            break
        finally:
            if hook_attached and callable(getattr(client, 'set_usage_hook', None)):
                try:
                    client.set_usage_hook(None)
                except Exception:
                    pass

        if not hook_attached:
            record_usage_fallback(
                ctx.session,
                plan_resp,
                tenant_id=ctx.tenant_id,
                user_id=uid,
                module='qa',
                target_id=target_id,
                model_name=model_name,
                call_type='chat',
            )

        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break

        raw_plan = getattr(plan_resp, 'content', None)
        if raw_plan is None:
            if isinstance(plan_resp, dict):
                raw_plan = plan_resp.get('content', '')
            elif isinstance(plan_resp, str):
                raw_plan = plan_resp
            else:
                raw_plan = ''

        mode, planned_tools, sugs = _parse_planner_decision(str(raw_plan or ''))
        for s in sugs:
            if s not in planner_suggestions:
                planner_suggestions.append(s)

        if mode == 'final':
            break
        if mode != 'call' or not planned_tools:
            planner_degraded = True
            break

        executed_any_in_round = False
        # 严格单线程顺序复用 SQLAlchemy Session 执行工具（web_search_gov 内部单独超时保护）
        for tool_name, tool_args in planned_tools[:MAX_TOOLS_PER_ROUND]:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break

            dedup_key = f'{tool_name}:{json.dumps(tool_args, ensure_ascii=False, sort_keys=True)}'
            if dedup_key in executed_keys:
                continue
            executed_keys.add(dedup_key)
            executed_any_in_round = True

            tool_fn = _TOOL_REGISTRY[tool_name]
            label = TOOL_LABELS.get(tool_name, '执行辅助检索')
            t_start = time.perf_counter()
            try:
                ok, summary, obs = tool_fn(ctx.tenant_id, ctx, tool_args)
            except Exception:
                ok = False
                summary = f'{label}暂时不可用，已跳过并继续分析'
                obs = summary
            duration_ms = max(0, int(round((time.perf_counter() - t_start) * 1000)))

            safe_summary = _clip_sanitized(summary, 160)
            safe_obs = _clip_sanitized(obs, TOOL_OBSERVATION_MAX_CHARS)
            step_dict = {
                'round': round_no,
                'action': tool_name,
                'label': label,
                'summary': safe_summary,
                'observation_preview': _make_preview(safe_obs),
                'duration_ms': duration_ms,
                'ok': bool(ok),
            }
            steps.append(step_dict)
            scratchpad.append(f'[{label}] {safe_summary}\n{safe_obs}')
            if tool_name != 'search_policy_clauses':
                tool_notes.append(f'【{label}】\n{safe_obs}')

            yield {'type': 'step', 'step': step_dict}

            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break

        if cancelled or not executed_any_in_round:
            break

    evidence_list = sorted(
        ctx.collected_evidence.values(),
        key=lambda ev: (-ev.score, ev.candidate.policy_id, ev.candidate.seq),
    )[:10]

    yield {
        'type': 'done',
        'result': {
            'steps': steps,
            'tool_notes': tool_notes,
            'evidence': evidence_list,
            'pol_map': dict(ctx.collected_pol_map),
            'scope_policy_ids': list(ctx.scope_policy_ids),
            'cross_policy_fallback': bool(ctx.cross_policy_fallback),
            'planner_suggestions': planner_suggestions,
            'planner_degraded': planner_degraded,
            'cancelled': cancelled,
        },
    }


# ── 上下文推荐追问生成（确定性 + 规划可选附带，零额外大模型调用） ─────────────

def _is_safe_suggestion(text: str) -> bool:
    s = (text or '').strip()
    if len(s) < 4 or len(s) > 40:
        return False
    if _INTERNAL_ID_HINT_RE.search(s):
        return False
    return True


def generate_suggested_questions(
    *,
    question: str,
    question_type: str,
    target_policy_title: Optional[str] = None,
    has_attachments: bool = False,
    has_evidence: bool = False,
    match_gaps: Optional[list[str]] = None,
    self_check_gaps: Optional[list[str]] = None,
    planner_suggestions: Optional[list[str]] = None,
) -> list[str]:
    """生成 2-3 条上下文相关推荐追问（<= 40 字，无内部 ID/裸码，零额外 LLM 调用）。"""
    clean_q = (question or '').strip()
    out: list[str] = []

    def _push(item: str) -> None:
        cand = re.sub(r'\s+', ' ', (item or '').strip())
        if not cand or cand == clean_q or cand in out:
            return
        if _is_safe_suggestion(cand):
            out.append(cand)

    for ps in (planner_suggestions or []):
        _push(ps)
        if len(out) >= 3:
            return out[:3]

    if question_type == 'greeting_guide':
        for q in (
            '高新技术企业认定的研发费用占比要求是什么？',
            '结合我司画像，目前最匹配的重点政策有哪些？',
            '研发费用税前加计扣除的适用口径是什么？',
        ):
            _push(q)
        return out[:3]

    if has_attachments:
        _push('结合已上传补充材料，逐条核对核心申报门槛？')
        _push('这份材料还缺少哪些申报必备佐证要点？')

    if self_check_gaps:
        _push('针对自评中的缺口项，下一步建议如何补齐？')

    if match_gaps:
        gap_str = '、'.join(match_gaps[:2])
        cand = f'针对{gap_str}短板，有哪些可优先准备的方向？'
        _push(cand if len(cand) <= 40 else '针对当前匹配短板，建议优先补齐哪些条件？')

    if question_type == 'qualification_analysis':
        _push('这项政策的核心适用条件和硬性指标有哪些？')
        _push('申报该政策需要提前准备哪些关键佐证材料？')
    elif question_type == 'version_comparison':
        _push('现行版本在申报门槛和资助方式上有哪些重点？')
        _push('对照我司当前画像，现行版本需要注意什么？')
    elif target_policy_title:
        _push('这项政策的申报时限和受理渠道是什么？')
        _push('结合我司企业画像，该政策存在哪些潜在差距？')
        _push('申报这项政策需要准备哪些核心材料清单？')
    elif has_evidence:
        _push('对照我司企业画像，这些政策的匹配差距在哪里？')
        _push('相关政策的关键申报节点和材料要求是什么？')
        _push('这几项政策之间是否存在重复申报限制？')
    else:
        _push('我司当前最值得优先关注的高匹配政策有哪些？')
        _push('高新技术企业认定与专精特新申报有何区别？')
        _push('如何通过适用条件自评清单排查申报缺口？')

    # 兜底补齐至少 2 条
    for fallback in (
        '这项政策的申报流程和材料清单是什么？',
        '对照我司画像，目前还有哪些待核实条件？',
        '库内还有哪些与我司行业相关的支持政策？',
    ):
        if len(out) >= 3:
            break
        _push(fallback)

    return out[:3]
