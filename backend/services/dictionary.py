# -*- coding: utf-8 -*-
"""C2 确定性字典与轻量画像关键词匹配服务（0 Token，不调用模型）。"""
from __future__ import annotations

import re
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from backend.models import Industry, Region

ATTR_KNOWN = 'KNOWN'
ATTR_UNKNOWN = 'UNKNOWN'
ATTR_NOT_APPLICABLE = 'NOT_APPLICABLE'

ALLOWED_SCALES: tuple[str, ...] = (
    '微型企业',
    '小型企业',
    '中小企业',
    '中型企业',
    '大型企业',
)

SCALE_ALIASES: dict[str, str] = {
    '微型': '微型企业',
    '微企': '微型企业',
    '小型': '小型企业',
    '小企': '小型企业',
    '小微企业': '中小企业',
    '中小微企业': '中小企业',
    '中小微': '中小企业',
    '中小': '中小企业',
    '中型': '中型企业',
    '中企': '中型企业',
    '大型': '大型企业',
    '大企': '大型企业',
}

ALLOWED_POLICY_TYPES: tuple[str, ...] = (
    '资质认定',
    '财政补贴',
    '税收优惠',
    '研发创新',
    '人才支持',
    '合规义务',
    '融资支持',
    '产业扶持',
)

POLICY_TYPE_ALIASES: dict[str, str] = {
    '资质': '资质认定',
    '认定': '资质认定',
    '评价': '资质认定',
    '补贴': '财政补贴',
    '资助': '财政补贴',
    '奖励': '财政补贴',
    '资金支持': '财政补贴',
    '奖补': '财政补贴',
    '税收': '税收优惠',
    '减税': '税收优惠',
    '免税': '税收优惠',
    '加计扣除': '税收优惠',
    '研发': '研发创新',
    '科技创新': '研发创新',
    '技术创新': '研发创新',
    '人才': '人才支持',
    '引才': '人才支持',
    '合规': '合规义务',
    '备案': '合规义务',
    '年报': '合规义务',
    '融资': '融资支持',
    '贷款': '融资支持',
    '贴息': '融资支持',
    '产业': '产业扶持',
    '扶持': '产业扶持',
}

ALLOWED_QUALIFICATIONS: tuple[str, ...] = (
    '高新技术企业',
    '科技型中小企业',
    '创新型中小企业',
    '专精特新中小企业',
    '专精特新小巨人企业',
    '国家专精特新小巨人企业',
    '软件企业',
    '瞪羚企业',
    '独角兽企业',
    '信息安全服务资质',
    'ISO27001',
    'ISO9001',
    'CMMI',
)

QUALIFICATION_ALIASES: dict[str, str] = {
    '高企': '高新技术企业',
    '国家高新技术企业': '高新技术企业',
    '科小': '科技型中小企业',
    '国科小': '科技型中小企业',
    '创新型中小': '创新型中小企业',
    '专精特新': '专精特新中小企业',
    '省级专精特新': '专精特新中小企业',
    '小巨人': '专精特新小巨人企业',
    '专精特新小巨人': '专精特新小巨人企业',
    '专精特新“小巨人”': '专精特新小巨人企业',
    '专精特新"小巨人"': '专精特新小巨人企业',
    '国家级小巨人': '国家专精特新小巨人企业',
    '双软企业': '软件企业',
    'iso 27001': 'ISO27001',
    'iso27001': 'ISO27001',
    'iso 9001': 'ISO9001',
    'iso9001': 'ISO9001',
    'cmmi': 'CMMI',
}

ALLOWED_KEYWORDS: tuple[str, ...] = (
    '网络安全',
    '数据安全',
    '人工智能',
    '信息安全',
    '软件研发',
    '云计算',
    '物联网',
    '信创',
    '密码',
    '智能制造',
    '工业互联网',
    '绿色低碳',
    '大数据',
    '区块链',
    '集成电路',
    '生物医药',
    '高端装备',
    '新能源',
    '数字经济',
    '科技成果转化',
    '研发费用加计扣除',
)

KEYWORD_ALIASES: dict[str, str] = {
    '网安': '网络安全',
    '数安': '数据安全',
    'ai': '人工智能',
    '大模型': '人工智能',
    '机器学习': '人工智能',
    '信息技术应用创新': '信创',
    '商用密码': '密码',
    '密码技术': '密码',
    '软件开发': '软件研发',
    '芯片': '集成电路',
    '半导体': '集成电路',
}

# 地区/行业静态补充别名（不覆盖 DB 已有字段，仅提升简称命中率）
_REGION_EXTRA_ALIASES: dict[str, tuple[str, ...]] = {
    '110115': ('大兴区', '北京大兴', '大兴'),
    '110000': ('北京市', '北京'),
    '130000': ('河北省', '河北'),
    '210100': ('沈阳市', '沈阳'),
    '210000': ('辽宁省', '辽宁'),
}

_INDUSTRY_EXTRA_ALIASES: dict[str, tuple[str, ...]] = {
    'I65': ('软件和信息技术服务业', '软件服务', '软件开发', '软件', '信息技术', '网络安全', '数据安全', '信息安全', '人工智能'),
    'I64': ('互联网和相关服务', '互联网', '平台经济', '云服务'),
    'M73': ('研究和试验发展', '研发机构', '科研', '实验室'),
    'C34': ('通用设备制造业', '通用设备'),
    'C35': ('专用设备制造业', '专用设备', '高端装备'),
}

# 已知演示企业确定性最小事实（C2 §5.2 / §6 冻结，不编造未公开字段）
DEMO_ENTERPRISE_NAME = '北京双湃智安'
_DEMO_FACTS: dict[str, object] = {
    'region_code': '110000',
    'industry_code': 'I65',
    'scale': '中小企业',
    'qualifications': ['高新技术企业', '科技型中小企业'],
    'keywords': ['网络安全', '数据安全', '人工智能'],
    'policy_types': ['资质认定', '财政补贴', '税收优惠', '研发创新'],
}


def _split_aliases(raw: Optional[str]) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in re.split(r'[,，;；|/、\s]+', raw) if part.strip()]


def load_regions(session: Session) -> list[Region]:
    return session.query(Region).order_by(Region.region_code.asc()).all()


def load_industries(session: Session, *, selectable_only: bool = True) -> list[Industry]:
    query = session.query(Industry)
    if selectable_only:
        query = query.filter(Industry.is_selectable.is_(True))
    return query.order_by(Industry.industry_code.asc()).all()


def get_region_map(session: Session) -> dict[str, str]:
    return {row.region_code: row.region_name for row in load_regions(session)}


def get_industry_map(session: Session, *, selectable_only: bool = True) -> dict[str, str]:
    return {
        row.industry_code: row.industry_name
        for row in load_industries(session, selectable_only=selectable_only)
    }


def get_facets(session: Session) -> dict:
    """返回建档表单使用的受控字典（地区/行业来自全局库）。"""
    regions = [
        {
            'code': row.region_code,
            'name': row.region_name,
            'level': row.level,
            'parent_code': row.parent_code,
        }
        for row in load_regions(session)
    ]
    industries = [
        {
            'code': row.industry_code,
            'name': row.industry_name,
            'parent_code': row.parent_code,
        }
        for row in load_industries(session, selectable_only=True)
    ]
    return {
        'regions': regions,
        'industries': industries,
        'scales': list(ALLOWED_SCALES),
        'policy_types': list(ALLOWED_POLICY_TYPES),
        'qualifications': list(ALLOWED_QUALIFICATIONS),
        'keywords': list(ALLOWED_KEYWORDS),
    }


def _dedupe(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def normalize_scale(raw: Optional[str]) -> Optional[str]:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if cleaned in ALLOWED_SCALES:
        return cleaned
    return SCALE_ALIASES.get(cleaned)


_CONTROL_CHAR_RE = re.compile(r'[\x00-\x1f\x7f]')
_MEANINGFUL_TAG_RE = re.compile(r'[A-Za-z0-9\u4e00-\u9fff]')
_CUSTOM_TAG_MAX_LEN = 64


def _is_valid_custom_tag(text: str) -> bool:
    """判定是否为合理非空自定义业务标签（排纯标点、控制字符与超长异常项）。"""
    if not text or len(text) > _CUSTOM_TAG_MAX_LEN:
        return False
    if _CONTROL_CHAR_RE.search(text):
        return False
    return bool(_MEANINGFUL_TAG_RE.search(text))


def normalize_policy_types(values: Optional[Iterable[str]]) -> list[str]:
    if not values:
        return []
    allowed = set(ALLOWED_POLICY_TYPES)
    out: list[str] = []
    for raw in values:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip()
        if not cleaned:
            continue
        if cleaned in allowed:
            out.append(cleaned)
        elif cleaned in POLICY_TYPE_ALIASES:
            out.append(POLICY_TYPE_ALIASES[cleaned])
        elif _is_valid_custom_tag(cleaned):
            out.append(cleaned)
    return _dedupe(out)


def normalize_qualifications(values: Optional[Iterable[str]]) -> list[str]:
    if not values:
        return []
    allowed = set(ALLOWED_QUALIFICATIONS)
    out: list[str] = []
    for raw in values:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip()
        if not cleaned:
            continue
        if cleaned in allowed:
            out.append(cleaned)
        elif cleaned in QUALIFICATION_ALIASES:
            out.append(QUALIFICATION_ALIASES[cleaned])
        elif cleaned.lower() in QUALIFICATION_ALIASES:
            out.append(QUALIFICATION_ALIASES[cleaned.lower()])
        elif _is_valid_custom_tag(cleaned):
            out.append(cleaned)
    return _dedupe(out)


def normalize_keywords(values: Optional[Iterable[str]]) -> list[str]:
    if not values:
        return []
    allowed = set(ALLOWED_KEYWORDS)
    out: list[str] = []
    for raw in values:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip()
        if not cleaned:
            continue
        if cleaned in allowed:
            out.append(cleaned)
        elif cleaned in KEYWORD_ALIASES:
            out.append(KEYWORD_ALIASES[cleaned])
        elif cleaned.lower() in KEYWORD_ALIASES:
            out.append(KEYWORD_ALIASES[cleaned.lower()])
        elif _is_valid_custom_tag(cleaned):
            out.append(cleaned)
    return _dedupe(out)


def _match_region_from_text(session: Session, text: str) -> tuple[Optional[str], Optional[str]]:
    regions = load_regions(session)
    # 优先匹配更细层级（区县 -> 市 -> 省），排除全国 000000 自动猜测
    level_order = {'district': 0, 'municipal': 1, 'provincial': 2, 'national': 3}
    ordered = sorted(
        (r for r in regions if r.region_code != '000000'),
        key=lambda r: (level_order.get(r.level or '', 9), -len(r.region_name or '')),
    )
    for row in ordered:
        candidates = [row.region_name, *_split_aliases(row.aliases), *_REGION_EXTRA_ALIASES.get(row.region_code, ())]
        for token in candidates:
            if token and token in text:
                return row.region_code, row.region_name
    return None, None


def _match_industry_from_text(session: Session, text: str) -> tuple[Optional[str], Optional[str]]:
    industries = load_industries(session, selectable_only=True)
    # 优先精确名称，再匹配别名，按匹配词长度倒序
    candidates: list[tuple[int, str, str, str]] = []
    for row in industries:
        tokens = [row.industry_name, *_INDUSTRY_EXTRA_ALIASES.get(row.industry_code, ()), *_split_aliases(row.aliases)]
        for token in tokens:
            if token and len(token) >= 2:
                candidates.append((len(token), row.industry_code, row.industry_name, token))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    for _length, code, name, token in candidates:
        if token in text:
            return code, name
    return None, None


def _match_dict_values(text: str, canonical: tuple[str, ...], aliases: dict[str, str]) -> list[str]:
    lowered = text.lower()
    hits: list[str] = []
    for item in canonical:
        if item.lower() in lowered:
            hits.append(item)
    for alias, target in aliases.items():
        if len(alias) <= 2 and alias.isascii():
            if re.search(rf'(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])', lowered):
                hits.append(target)
        elif alias.lower() in lowered:
            hits.append(target)
    return _dedupe(hits)


def _match_scale(text: str) -> Optional[str]:
    for scale in ALLOWED_SCALES:
        if scale in text:
            return scale
    for alias, target in SCALE_ALIASES.items():
        if alias in text:
            return target
    return None


def build_attribute_status(
    *,
    region_code: Optional[str],
    industry_code: Optional[str],
    scale: Optional[str],
    policy_types: list[str],
    qualifications: list[str],
    keywords: list[str],
    existing: Optional[dict[str, str]] = None,
) -> dict[str, str]:
    """生成受控三态属性映射；空值绝不得标记为 KNOWN。"""
    existing_map = existing if isinstance(existing, dict) else {}

    def _state(key: str, has_value: bool) -> str:
        if has_value:
            return ATTR_KNOWN
        if existing_map.get(key) == ATTR_NOT_APPLICABLE:
            return ATTR_NOT_APPLICABLE
        return ATTR_UNKNOWN

    return {
        'region_code': _state('region_code', bool(region_code)),
        'industry_code': _state('industry_code', bool(industry_code)),
        'scale': _state('scale', bool(scale)),
        'policy_types': _state('policy_types', bool(policy_types)),
        'qualifications': _state('qualifications', bool(qualifications)),
        'keywords': _state('keywords', bool(keywords)),
        'employee_count': ATTR_UNKNOWN,
        'unified_social_credit_code': ATTR_UNKNOWN,
    }


def lookup_from_dictionary(session: Session, name: str, intro: Optional[str] = None) -> dict:
    """确定性字典匹配入口：未命中字段一律标记 UNKNOWN，不猜不编。"""
    clean_name = (name or '').strip()
    clean_intro = (intro or '').strip()
    combined = f'{clean_name}\n{clean_intro}'.strip()

    region_map = get_region_map(session)
    industry_map = get_industry_map(session, selectable_only=True)

    is_demo_hit = '双湃智安' in clean_name
    matched_fields: list[str] = []

    if is_demo_hit:
        region_code: Optional[str] = str(_DEMO_FACTS['region_code']) if _DEMO_FACTS['region_code'] in region_map else None
        industry_code: Optional[str] = str(_DEMO_FACTS['industry_code']) if _DEMO_FACTS['industry_code'] in industry_map else None
        scale: Optional[str] = str(_DEMO_FACTS['scale'])
        qualifications = list(_DEMO_FACTS['qualifications'])  # type: ignore[arg-type]
        keywords = list(_DEMO_FACTS['keywords'])  # type: ignore[arg-type]
        policy_types = _match_dict_values(clean_intro, ALLOWED_POLICY_TYPES, POLICY_TYPE_ALIASES) if clean_intro else []
        if clean_intro:
            qualifications = _dedupe([
                *qualifications,
                *_match_dict_values(clean_intro, ALLOWED_QUALIFICATIONS, QUALIFICATION_ALIASES),
            ])
            keywords = _dedupe([
                *keywords,
                *_match_dict_values(clean_intro, ALLOWED_KEYWORDS, KEYWORD_ALIASES),
            ])
        matched_fields.append('demo_enterprise_card')
    else:
        region_code, _ = _match_region_from_text(session, combined)
        industry_code, _ = _match_industry_from_text(session, combined)
        scale = _match_scale(combined)
        qualifications = _match_dict_values(combined, ALLOWED_QUALIFICATIONS, QUALIFICATION_ALIASES)
        keywords = _match_dict_values(combined, ALLOWED_KEYWORDS, KEYWORD_ALIASES)
        policy_types = _match_dict_values(combined, ALLOWED_POLICY_TYPES, POLICY_TYPE_ALIASES)
        if region_code:
            matched_fields.append('region_code')
        if industry_code:
            matched_fields.append('industry_code')
        if scale:
            matched_fields.append('scale')
        if qualifications:
            matched_fields.append('qualifications')
        if keywords:
            matched_fields.append('keywords')
        if policy_types:
            matched_fields.append('policy_types')

    attr_status = build_attribute_status(
        region_code=region_code,
        industry_code=industry_code,
        scale=scale,
        policy_types=policy_types,
        qualifications=qualifications,
        keywords=keywords,
    )

    draft = {
        'name': clean_name,
        'region_code': region_code,
        'region_name': region_map.get(region_code) if region_code else None,
        'industry_code': industry_code,
        'industry_name': industry_map.get(industry_code) if industry_code else None,
        'scale': scale,
        'policy_types': policy_types,
        'qualifications': qualifications,
        'keywords': keywords,
    }
    return {
        'draft': draft,
        'attribute_status': attr_status,
        'provenance': {
            'source': 'dictionary',
            'demo_card_matched': is_demo_hit,
            'matched_fields': matched_fields,
        },
    }
