# -*- coding: utf-8 -*-
"""C4 确定性政策匹配引擎（0-Token、全程 Decimal、无副作用）。

严格对齐 AGENTS.md 铁律 1/2 与 docs/architecture/02-核心算法移植蓝本.md §一：
- 三级硬过滤：地区前缀 -> 行业交集 -> 窗口判定（status/deadline/effective_to/effective_from）；
- 权重从 config/matching.yaml 读取（含同值默认常量），全程使用 Decimal，严禁 float；
- 稳定排序：(-score, deadline or date.max, policy_id)；
- 兼容 link_only 政策（raw_text 为 None 时安全转空串）；
- 禁止标准输出打印，不写库、不调模型、不联网。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import yaml

CONFIG_PATH = Path(__file__).resolve().parents[1] / 'config' / 'matching.yaml'
SCORE_QUANT = Decimal('0.0001')
ZERO = Decimal('0')
ONE = Decimal('1')
LINK_ONLY_LABEL = '正文待补充（仅外链）'

_RESEARCH_TEAM_KWS: tuple[str, ...] = (
    '高校', '高等学校', '科研院所', '研究院所', '自然科学基金', '重点研发计划',
    '国家重点实验室', '重点实验室', '实验室', '科研项目', '博士后', '基础研究',
    '教育厅', '教委', '教育部', '基金委', '科研团队', '科研机构',
)
_CONSORTIUM_KWS: tuple[str, ...] = (
    '产学研', '创新联合体', '联合申报', '校企合作', '协同创新',
)
_ENTERPRISE_KWS: tuple[str, ...] = (
    '高新技术企业', '专精特新', '中小企业', '小微企业', '科技型中小企业',
    '企业研发', '企业税收', '企业认定',
)
_STRICT_ENTERPRISE_ONLY_KWS: tuple[str, ...] = (
    '高新技术企业', '专精特新中小企业', '专精特新“小巨人”', '专精特新小巨人',
    '科技型中小企业', '小微企业税收', '小型微利企业',
)


def infer_eligible_subjects(
    title: Optional[str],
    issuer: Optional[str] = None,
    raw_text: Optional[str] = None,
    policy_type: Optional[str] = None,
) -> list[str]:
    """纯确定性推断政策适用主体列表（enterprise / research_team / consortium）。"""
    _ = policy_type
    head = f'{title or ""}\n{issuer or ""}'
    body = f'{head}\n{raw_text or ""}'

    has_rt = any(kw in body for kw in _RESEARCH_TEAM_KWS)
    has_con = any(kw in body for kw in _CONSORTIUM_KWS)
    has_ent = any(kw in body for kw in _ENTERPRISE_KWS)
    has_strict_ent = any(kw in body for kw in _STRICT_ENTERPRISE_ONLY_KWS)

    if has_strict_ent and not has_rt and not has_con:
        return ['enterprise']

    out: list[str] = []
    if has_ent:
        out.append('enterprise')
    if has_rt:
        out.append('research_team')
    if has_con:
        out.append('consortium')

    if not out:
        return ['enterprise', 'research_team']
    return out


def is_subject_excluded(profile: Any, policy: Any) -> bool:
    """判定政策是否因适用主体不符被剔除（仅对 research_team 生效，enterprise 永不剔除）。"""
    subject_type = str(_get_attr(profile, 'subject_type') or 'enterprise').strip().lower()
    if subject_type != 'research_team':
        return False
    elig = _normalize_codes(_get_attr(policy, 'eligible_subjects'))
    if not elig:
        return False
    return ('research_team' not in elig) and ('consortium' not in elig)


@dataclass(frozen=True)
class MatchingWeights:
    region_national: Decimal = Decimal('0.20')
    region_provincial: Decimal = Decimal('0.25')
    region_local: Decimal = Decimal('0.30')
    industry_matched: Decimal = Decimal('0.30')
    industry_missing: Decimal = Decimal('0.10')
    policy_type_matched: Decimal = Decimal('0.20')
    policy_type_missing: Decimal = Decimal('0.08')
    policy_type_unmatched: Decimal = Decimal('0.00')
    keyword_per_hit: Decimal = Decimal('0.05')
    keyword_max_hits: int = 3
    timeliness_with_deadline: Decimal = Decimal('0.05')
    timeliness_open_ended: Decimal = Decimal('0.03')
    timeliness_closed: Decimal = Decimal('0.00')
    decay_missing_industry: Decimal = Decimal('0.80')
    decay_missing_policy_type: Decimal = Decimal('0.80')
    threshold_strong: Decimal = Decimal('0.70')
    threshold_possible: Decimal = Decimal('0.40')


def _to_decimal(val: Any, default: Decimal) -> Decimal:
    if val is None:
        return default
    return Decimal(str(val))


def load_matching_weights(config_path: Optional[Path] = None) -> MatchingWeights:
    """从 config/matching.yaml 读取权重（全部转为 Decimal）；缺文件时使用冻结默认常量。"""
    target = config_path or CONFIG_PATH
    defaults = MatchingWeights()
    if not target.is_file():
        return defaults
    with open(target, 'r', encoding='utf-8') as f:
        raw = yaml.safe_load(f) or {}
    w = raw.get('weights') or {}
    reg = w.get('region') or {}
    ind = w.get('industry') or {}
    pt = w.get('policy_type') or {}
    kw = w.get('keyword') or {}
    tm = w.get('timeliness') or {}
    dec = raw.get('decay') or {}
    thr = raw.get('thresholds') or {}

    return MatchingWeights(
        region_national=_to_decimal(reg.get('national'), defaults.region_national),
        region_provincial=_to_decimal(reg.get('provincial'), defaults.region_provincial),
        region_local=_to_decimal(reg.get('local'), defaults.region_local),
        industry_matched=_to_decimal(ind.get('matched'), defaults.industry_matched),
        industry_missing=_to_decimal(ind.get('missing'), defaults.industry_missing),
        policy_type_matched=_to_decimal(pt.get('matched'), defaults.policy_type_matched),
        policy_type_missing=_to_decimal(pt.get('missing'), defaults.policy_type_missing),
        policy_type_unmatched=_to_decimal(pt.get('unmatched'), defaults.policy_type_unmatched),
        keyword_per_hit=_to_decimal(kw.get('per_hit'), defaults.keyword_per_hit),
        keyword_max_hits=int(kw.get('max_hits', defaults.keyword_max_hits)),
        timeliness_with_deadline=_to_decimal(tm.get('with_deadline'), defaults.timeliness_with_deadline),
        timeliness_open_ended=_to_decimal(tm.get('open_ended'), defaults.timeliness_open_ended),
        timeliness_closed=_to_decimal(tm.get('closed'), defaults.timeliness_closed),
        decay_missing_industry=_to_decimal(dec.get('missing_industry'), defaults.decay_missing_industry),
        decay_missing_policy_type=_to_decimal(dec.get('missing_policy_type'), defaults.decay_missing_policy_type),
        threshold_strong=_to_decimal(thr.get('strong'), defaults.threshold_strong),
        threshold_possible=_to_decimal(thr.get('possible'), defaults.threshold_possible),
    )


def _get_attr(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _normalize_codes(values: Optional[Iterable[str]]) -> list[str]:
    if not values:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in values:
        if item is None:
            continue
        cleaned = str(item).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _extract_profile_industries(profile: Any) -> set[str]:
    codes = _get_attr(profile, 'industry_codes')
    if codes:
        if isinstance(codes, str):
            return set(_normalize_codes([codes]))
        return set(_normalize_codes(codes))
    single = _get_attr(profile, 'industry_code')
    if single:
        cleaned = str(single).strip()
        if cleaned:
            return {cleaned}
    return set()


def region_prefix(region_code: Optional[str]) -> str:
    """计算行政区划前缀：全国 00、省级前 2 位、市级前 4 位、区县完整 6 位。"""
    cleaned = str(region_code or '').strip()
    if not cleaned or cleaned == '000000':
        return '00'
    if len(cleaned) == 6 and cleaned.endswith('0000'):
        return cleaned[:2]
    if len(cleaned) == 6 and cleaned.endswith('00'):
        return cleaned[:4]
    return cleaned


def _region_score(policy_region: str, weights: MatchingWeights) -> tuple[Decimal, str]:
    if not policy_region or policy_region == '000000':
        return weights.region_national, '全国通用政策覆盖企业所在地区'
    if len(policy_region) == 6 and policy_region.endswith('0000'):
        return weights.region_provincial, '省级政策覆盖企业所在地区'
    return weights.region_local, '市/区级政策精准匹配企业所在地区'


def window_reason(policy: Any, as_of: date) -> Optional[str]:
    """判定政策窗口不可用原因（拆分 status / deadline / effective_to / effective_from）。"""
    status = str(_get_attr(policy, 'status') or '').strip()
    if status and status != 'active':
        return f'状态={status}'
    if not status:
        return '状态=未知'

    deadline: Optional[date] = _get_attr(policy, 'deadline')
    if deadline is not None and deadline < as_of:
        return '已过截止日'

    effective_to: Optional[date] = _get_attr(policy, 'effective_to')
    if effective_to is not None and effective_to < as_of:
        return '已过适用期'

    effective_from: Optional[date] = _get_attr(policy, 'effective_from')
    if effective_from is not None and effective_from > as_of:
        return '未生效'

    return None


def _quant(val: Decimal) -> Decimal:
    return val.quantize(SCORE_QUANT, rounding=ROUND_HALF_UP)


def score_pair(
    profile: Any,
    policy: Any,
    industries: Optional[Iterable[str]],
    as_of: Optional[date] = None,
    include_closed: bool = False,
    weights: Optional[MatchingWeights] = None,
) -> Optional[dict[str, Any]]:
    """对单个 (profile, policy) 执行三级硬过滤与 Decimal 打分，不写库不调模型。"""
    w = weights or load_matching_weights()
    ref_date = as_of or date.today()

    subject_type = str(_get_attr(profile, 'subject_type') or 'enterprise').strip().lower() or 'enterprise'
    is_research_team = (subject_type == 'research_team')
    raw_elig = _get_attr(policy, 'eligible_subjects')
    elig_list = _normalize_codes(raw_elig) if isinstance(raw_elig, (list, tuple, set)) else []

    # 0. 双主体适用主体过滤（仅科研团队过滤纯企业政策；企业主体 100% 保持原逻辑）
    if is_research_team and elig_list and ('research_team' not in elig_list) and ('consortium' not in elig_list):
        return None

    rmeta = _get_attr(profile, 'research_meta')
    rmeta_dict = rmeta if isinstance(rmeta, Mapping) else {}
    region_name_map = _get_attr(profile, 'region_name_map')
    reg_name_lookup = region_name_map if isinstance(region_name_map, Mapping) else {}

    profile_region = str(_get_attr(profile, 'region_code') or '').strip()
    policy_region = str(_get_attr(policy, 'region_code') or '').strip()
    explicit_prefix = _get_attr(policy, 'region_prefix')
    pol_prefix = str(explicit_prefix).strip() if explicit_prefix else region_prefix(policy_region)

    # 1. 地区硬过滤：全国通配；企业仅主地区；科研团队支持主地区 + secondary_regions 协同地区
    is_national = (policy_region == '000000' or pol_prefix == '00')
    matched_secondary_code: Optional[str] = None
    if not is_national:
        if profile_region and profile_region.startswith(pol_prefix):
            pass
        elif is_research_team:
            sec_regions = _normalize_codes(rmeta_dict.get('secondary_regions'))
            for sec_rc in sec_regions:
                if sec_rc.startswith(pol_prefix):
                    matched_secondary_code = sec_rc
                    break
            if matched_secondary_code is None:
                return None
        else:
            return None

    # 预先准备正文与关键词（科研团队融合 research_fields + keywords，用于跨行业防误杀与维度 D 加权）
    title_text = str(_get_attr(policy, 'title') or '')
    body_text = str(_get_attr(policy, 'raw_text') or '')
    haystack = f'{title_text}\n{body_text}'
    if is_research_team:
        r_fields = _normalize_codes(rmeta_dict.get('research_fields'))
        raw_kws = _normalize_codes(_get_attr(profile, 'keywords'))
        profile_keywords = _normalize_codes([*r_fields, *raw_kws])
    else:
        profile_keywords = _normalize_codes(_get_attr(profile, 'keywords'))

    hit_keywords: list[str] = []
    for kw in profile_keywords:
        if kw in haystack:
            hit_keywords.append(kw)
            if len(hit_keywords) >= w.keyword_max_hits:
                break

    # 2. 行业硬过滤：政策有标签且无交集 -> 企业直接剔除；科研团队若方向命中则降档跨行业参考放行
    profile_industries = _extract_profile_industries(profile)
    policy_industries = set(_normalize_codes(industries))
    common_industries = sorted(profile_industries & policy_industries)
    cross_industry_ref = False
    if policy_industries and not common_industries:
        if is_research_team and hit_keywords:
            cross_industry_ref = True
        else:
            return None

    # 3. 窗口判定：关闭项按 include_closed 决定剔除或封顶 low
    closed_reason = window_reason(policy, ref_date)
    window_closed = closed_reason is not None
    if window_closed and not include_closed:
        return None

    matched_fields: list[str] = []
    match_reasons: list[str] = []
    decay = ONE

    # 维度 A：地区
    reg_score, reg_desc = _region_score(policy_region, w)
    region_name = _get_attr(policy, 'region_name') or ('全国' if is_national else reg_name_lookup.get(policy_region) or policy_region)
    matched_fields.append(f'地区:{region_name}')
    if is_research_team and not is_national:
        if matched_secondary_code is not None:
            sec_label = reg_name_lookup.get(matched_secondary_code) or region_name
            match_reasons.append(f'协同地区匹配：{sec_label} · {reg_desc}（{region_name}）')
        else:
            match_reasons.append(f'主地区匹配：{reg_desc}（{region_name}）')
    else:
        match_reasons.append(f'地区覆盖：{reg_desc}（{region_name}）')

    # 维度 B：行业
    if policy_industries and common_industries:
        ind_score = w.industry_matched
        matched_fields.append(f"行业:{','.join(common_industries)}")
        if is_research_team:
            match_reasons.append('行业命中：政策面向领域与科研团队所属行业一致')
        else:
            match_reasons.append('行业命中：政策面向行业与企业所属行业一致')
    elif cross_industry_ref:
        ind_score = w.industry_missing
        decay *= w.decay_missing_industry
        matched_fields.append('行业:科研方向跨行业参考')
        match_reasons.append('行业放行：科研方向命中，跨行业参考（已按规则降档 ×0.80）')
    else:
        ind_score = w.industry_missing
        decay *= w.decay_missing_industry
        matched_fields.append('行业:未标注')
        match_reasons.append('行业放行：政策未标注行业范围（已按规则降档 ×0.80）')

    # 维度 C：政策类型
    profile_policy_types = set(_normalize_codes(_get_attr(profile, 'policy_types')))
    policy_type = str(_get_attr(policy, 'policy_type') or '').strip()
    subject_label = '科研团队' if is_research_team else '企业'
    if not policy_type:
        pt_score = w.policy_type_missing
        decay *= w.decay_missing_policy_type
        matched_fields.append('类型:未标注')
        match_reasons.append('类型放行：政策未标注类型（已按规则降档 ×0.80）')
    elif policy_type in profile_policy_types:
        pt_score = w.policy_type_matched
        matched_fields.append(f'类型:{policy_type}')
        match_reasons.append(f'类型命中：符合{subject_label}关注类型「{policy_type}」')
    else:
        pt_score = w.policy_type_unmatched
        if profile_policy_types:
            match_reasons.append(f'类型参考：政策类型为「{policy_type}」，未在当前关注类型内')
        else:
            match_reasons.append(f'类型参考：{subject_label}尚未设置关注类型偏好（政策为「{policy_type}」）')

    # 维度 D：关键词 / 科研方向（安全处理 link_only 的 raw_text=None）
    kw_score = w.keyword_per_hit * Decimal(len(hit_keywords))
    if hit_keywords:
        matched_fields.append(f"关键词:{','.join(hit_keywords)}")
        if is_research_team:
            match_reasons.append(f"科研方向/关键词命中：{'、'.join(hit_keywords)}（计 {len(hit_keywords)}/{w.keyword_max_hits} 个）")
        else:
            match_reasons.append(f"关键词命中：{'、'.join(hit_keywords)}（计 {len(hit_keywords)}/{w.keyword_max_hits} 个）")

    # 维度 E：时效
    deadline: Optional[date] = _get_attr(policy, 'deadline')
    if window_closed:
        tm_score = w.timeliness_closed
        matched_fields.append(f'窗口:{closed_reason}')
        match_reasons.append(f'窗口状态：{closed_reason}（仅作参考，分档封顶较低相关）')
    elif deadline is not None:
        tm_score = w.timeliness_with_deadline
        days_left = (deadline - ref_date).days
        matched_fields.append(f'截止:{deadline.isoformat()}')
        if days_left == 0:
            match_reasons.append(f'申报窗口：今日截止（{deadline.isoformat()}）')
        else:
            match_reasons.append(f'申报窗口：有效期内，距截止还有 {days_left} 天（{deadline.isoformat()}）')
    else:
        tm_score = w.timeliness_open_ended
        matched_fields.append('窗口:长期/无固定截止日')
        match_reasons.append('申报窗口：当前现行有效，无固定截止日')

    # 科研团队申报方式标注（独立牵头 vs 产学研联合）
    application_mode_hint: Optional[str] = None
    if is_research_team:
        if (not elig_list) or ('research_team' in elig_list):
            application_mode_hint = '高校/科研团队可独立牵头'
            match_reasons.append(f'申报方式：{application_mode_hint}')
        elif 'consortium' in elig_list:
            collabs = _normalize_codes(rmeta_dict.get('collab_enterprises'))
            collab_name = collabs[0] if collabs else '合作企业'
            application_mode_hint = f'适合与合作企业（如{collab_name}）产学研联合申报'
            match_reasons.append(f'申报方式：{application_mode_hint}')

    raw_total = reg_score + ind_score + pt_score + kw_score + tm_score
    final_score = _quant(raw_total * decay)

    if window_closed:
        relevance = 'low'
    elif final_score >= w.threshold_strong:
        relevance = 'strong'
    elif final_score >= w.threshold_possible:
        relevance = 'possible'
    else:
        relevance = 'low'

    content_status = str(_get_attr(policy, 'content_status') or 'link_only').strip()
    is_link_only = content_status == 'link_only'
    body_status_label = _get_attr(policy, 'body_status_label') or (LINK_ONLY_LABEL if is_link_only else None)
    auto_interp = bool(_get_attr(policy, 'auto_interpretation_enabled', False)) and not is_link_only

    return {
        'policy_id': str(_get_attr(policy, 'policy_id') or ''),
        'title': title_text,
        'issuer': _get_attr(policy, 'issuer'),
        'document_no': _get_attr(policy, 'document_no'),
        'region_code': policy_region or None,
        'region_name': _get_attr(policy, 'region_name'),
        'policy_type': policy_type or None,
        'source_url': _get_attr(policy, 'source_url'),
        'status': str(_get_attr(policy, 'status') or ''),
        'published_at': _get_attr(policy, 'published_at'),
        'effective_from': _get_attr(policy, 'effective_from'),
        'effective_to': _get_attr(policy, 'effective_to'),
        'deadline': deadline,
        'relevance': relevance,
        'score': final_score,
        'score_breakdown': {
            'region': _quant(reg_score),
            'industry': _quant(ind_score),
            'policy_type': _quant(pt_score),
            'keyword': _quant(kw_score),
            'timeliness': _quant(tm_score),
            'decay': _quant(decay),
        },
        'matched_fields': matched_fields,
        'match_reasons': match_reasons,
        'matched_keywords': hit_keywords,
        'window_closed': window_closed,
        'window_reason': closed_reason,
        'content_status': content_status,
        'body_status_label': body_status_label,
        'auto_interpretation_enabled': auto_interp,
        'eligible_subjects': elig_list if elig_list else None,
        'application_mode_hint': application_mode_hint,
    }


def rank_matches(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """稳定排序：(-score, deadline or date.max, policy_id)，且剔除无原因项。"""
    valid = [it for it in items if it and it.get('match_reasons')]
    valid.sort(key=lambda it: (
        -it['score'],
        it['deadline'] if it.get('deadline') is not None else date.max,
        str(it.get('policy_id') or ''),
    ))
    return valid
