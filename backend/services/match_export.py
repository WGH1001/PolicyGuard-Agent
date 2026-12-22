# -*- coding: utf-8 -*-
"""C9.15 企业有效可申请政策批量导出服务（.docx / .csv，零新增依赖、严格多租户隔离）。

约束与边界：
- 复用 backend/services/matching.py 既有匹配函数与 core/matching.py::window_reason，不修改冻结签名；
- applicable_only=True 时执行二次硬校验：status == 'active' 且 window_reason(policy, ref_date) is None；
- 仅引用 status == 'published' 且 is_current == True 的已发布解读，严禁泄出 pending_review / rejected 草稿；
- link_only 政策统一标「正文待补充（仅外链）」，严禁编造或补写正文；
- 严禁透出 policy_id / clause_id / file_id / storage_key / review_code / tenant_id / model_env / model_name / 裸区划或行业编码；
- CSV 实施公式注入转义（= / + / - / @ 前置制表符）并以 UTF-8-SIG + CRLF 输出；
- 文件名使用 RFC 5987 双编码；导出成功后同事务写入 AuditLog，由路由层先 commit 再流式输出。
"""
from __future__ import annotations

import csv
from datetime import date, datetime
from decimal import Decimal
import io
import re
from typing import Any, Optional
from urllib.parse import quote as url_quote

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from sqlalchemy.orm import Session

from backend.models import AuditLog, Policy, PolicyCondition, PolicyInterpretation
from backend.services import dictionary as dict_svc
from backend.services.enterprise import EnterpriseServiceError
from backend.services.matching import (
    _compute_all_for_profile,
    _profile_summary,
    _require_tenant_id,
    _resolve_target_profile,
)
from core.matching import LINK_ONLY_LABEL, window_reason

EXPORT_DISCLAIMER = (
    '本报告仅基于企业轻量画像与政策公开信息执行预检与筛选汇总，'
    '不构成申报资格认定，不承诺申报通过，也不替代官方审核。'
)
VALID_FORMATS = frozenset({'docx', 'csv'})
VALID_TIERS = frozenset({'strong', 'possible', 'low'})
DEFAULT_TIERS: tuple[str, ...] = ('strong', 'possible')
TIER_LABELS: dict[str, str] = {
    'strong': '强相关',
    'possible': '可能相关',
    'low': '较低相关',
}
POLICY_STATUS_LABELS: dict[str, str] = {
    'active': '现行有效',
    'revised': '已修订',
    'revoked': '已废止',
    'superseded': '已被替代',
    'closed': '已关闭',
}
DOCX_MEDIA_TYPE = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
CSV_MEDIA_TYPE = 'text/csv; charset=utf-8'
CSV_HEADERS: tuple[str, ...] = (
    '序号',
    '政策标题',
    '发文机关',
    '文号',
    '适用地区',
    '政策类型',
    '匹配档位',
    '匹配分值',
    '窗口状态',
    '申报截止日',
    '剩余天数',
    '生效起',
    '生效止',
    '原文状态',
    '匹配理由',
    '已发布解读摘要',
    '关键适用条件',
    '官方原文链接',
    '免责说明',
)
_INTERP_SUMMARY_SECTIONS: tuple[str, ...] = (
    '一句话结论',
    '谁可能受影响',
    '关键条件与时间',
    '下一步建议',
)
_SAFE_URL_RE = re.compile(r'^https?://\S+$', re.IGNORECASE)
_INVALID_FILENAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')
_CSV_FORMULA_PREFIXES = ('=', '+', '-', '@')
_MAX_CONDITIONS_PER_POLICY = 5


def _sanitize_csv_cell(value: Any) -> str:
    """防御 Excel/WPS CSV 公式注入（含首字符与去前导空白后首字符）。"""
    text = '' if value is None else str(value)
    stripped = text.lstrip(' \t\r\n')
    if (text and text[0] in _CSV_FORMULA_PREFIXES) or (
        stripped and stripped[0] in _CSV_FORMULA_PREFIXES
    ):
        return '\t' + text
    return text


def _safe_http_url(url: Optional[str]) -> str:
    raw = str(url or '').strip()
    if raw and _SAFE_URL_RE.match(raw):
        return raw
    return ''


def _format_score(value: Any) -> str:
    if isinstance(value, Decimal):
        return format(value, 'f')
    if value is None:
        return '0.0000'
    return str(value)


def _format_date(value: Optional[date]) -> str:
    if value is None:
        return '—'
    return value.isoformat()


def _remaining_days_label(deadline: Optional[date], ref_date: date) -> str:
    if deadline is None:
        return '常年受理 / 详见原文'
    delta = (deadline - ref_date).days
    if delta >= 0:
        return f'剩余 {delta} 天'
    return f'已截止 {abs(delta)} 天'


def _window_status_label(policy: Policy, ref_date: date) -> str:
    reason = window_reason(policy, ref_date)
    if reason is None:
        return '有效期内可申请'
    if reason.startswith('状态='):
        raw_status = reason.split('=', 1)[1].strip().lower()
        cn_status = POLICY_STATUS_LABELS.get(raw_status, '非现行状态')
        return f'不可申报（{cn_status}）'
    return f'不可申报（{reason}）'


def _content_status_label(content_status: Optional[str]) -> str:
    if str(content_status or '').strip() == 'full_text':
        return '有正文'
    return LINK_ONLY_LABEL


def _resolve_region_label(
    policy: Policy,
    match_item: dict[str, Any],
    region_map: dict[str, str],
) -> str:
    code = str(policy.region_code or '').strip()
    for candidate in (policy.region_name, match_item.get('region_name')):
        cleaned = str(candidate or '').strip()
        if cleaned and cleaned != code:
            return cleaned
    if code == '000000':
        return '全国'
    if code and code in region_map:
        return region_map[code]
    return '全国' if not code else '未标注地区'


def _clean_match_reasons(
    reasons: list[Any],
    policy_region_code: str,
    region_label: str,
) -> list[str]:
    out: list[str] = []
    for raw in reasons or []:
        text = str(raw or '').strip()
        if not text:
            continue
        if policy_region_code and region_label and policy_region_code in text:
            text = text.replace(policy_region_code, region_label)
        out.append(text)
    return out


def _extract_conditions_summary(
    conditions: list[PolicyCondition],
    max_items: int = _MAX_CONDITIONS_PER_POLICY,
) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for cond in conditions:
        text = re.sub(r'\s+', ' ', str(cond.quote or '')).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        if len(text) > 220:
            text = text[:217].rstrip() + '…'
        out.append(text)
        if len(out) >= max_items:
            break
    return out


def _extract_interpretation_summary(
    interp: Optional[PolicyInterpretation],
    content_status: str,
) -> tuple[list[tuple[str, str]], str]:
    """返回 (段名与正文列表, 单串摘要)；严格仅使用已发布且当前生效的解读。"""
    if str(content_status or '').strip() != 'full_text':
        return [], LINK_ONLY_LABEL
    if (
        interp is None
        or str(interp.status or '').strip() != 'published'
        or not bool(interp.is_current)
    ):
        return [], '尚未生成已发布解读'

    raw_sections = interp.sections if isinstance(interp.sections, list) else []
    by_name: dict[str, str] = {}
    for sec in raw_sections:
        if not isinstance(sec, dict):
            continue
        name = str(sec.get('section') or '').strip()
        content = re.sub(r'\s+', ' ', str(sec.get('content') or '')).strip()
        if name and content:
            by_name[name] = content

    ordered: list[tuple[str, str]] = []
    for sec_name in _INTERP_SUMMARY_SECTIONS:
        if sec_name in by_name:
            ordered.append((sec_name, by_name[sec_name]))

    if not ordered:
        return [], '尚未生成已发布解读'

    flat_parts = [f'【{name}】{body}' for name, body in ordered]
    return ordered, '；'.join(flat_parts)


def build_content_disposition(
    ent_name: str,
    as_of: date,
    fmt: str,
    *,
    applicable_only: bool = True,
    subject_type: str = 'enterprise',
) -> str:
    """构造带 ASCII 兜底与 RFC 5987 UTF-8 中文文件名的 Content-Disposition。"""
    is_rt = str(subject_type or 'enterprise').strip().lower() == 'research_team'
    safe_name = _INVALID_FILENAME_RE.sub('', str(ent_name or '').strip())
    safe_name = re.sub(r'\s+', '', safe_name)[:32] or ('科研团队' if is_rt else '企业')
    if is_rt:
        prefix = '科研团队有效可申报政策汇总' if applicable_only else '科研团队匹配政策汇总'
    else:
        prefix = '有效可申报政策汇总' if applicable_only else '匹配政策汇总'
    ascii_name = f'policy_matches_{as_of.isoformat()}.{fmt}'
    cn_name = f'{prefix}_{safe_name}_{as_of.isoformat()}.{fmt}'
    encoded = url_quote(cn_name, safe='')
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}'


def _apply_cn_font(run: Any, size_pt: float, *, bold: bool = False, color: Optional[RGBColor] = None) -> None:
    run.font.name = '微软雅黑'
    run.font.size = Pt(size_pt)
    run.bold = bold
    if color is not None:
        run.font.color.rgb = color
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn('w:rFonts'))
    if rfonts is None:
        from docx.oxml import OxmlElement
        rfonts = OxmlElement('w:rFonts')
        rpr.append(rfonts)
    rfonts.set(qn('w:eastAsia'), '微软雅黑')
    rfonts.set(qn('w:ascii'), '微软雅黑')
    rfonts.set(qn('w:hAnsi'), '微软雅黑')


def _add_styled_paragraph(
    doc: Document,
    text: str,
    *,
    size_pt: float = 10.5,
    bold: bool = False,
    color: Optional[RGBColor] = None,
    space_before: float = 0,
    space_after: float = 4,
) -> Any:
    para = doc.add_paragraph()
    para.paragraph_format.space_before = Pt(space_before)
    para.paragraph_format.space_after = Pt(space_after)
    run = para.add_run(text)
    _apply_cn_font(run, size_pt, bold=bold, color=color)
    return para


def _build_docx_bytes(
    *,
    profile_info: dict[str, Any],
    ref_date: date,
    applicable_only: bool,
    selected_tiers: list[str],
    keyword: str,
    rows: list[dict[str, Any]],
) -> bytes:
    doc = Document()
    normal_style = doc.styles['Normal']
    normal_style.font.name = '微软雅黑'
    normal_style.font.size = Pt(10)
    normal_rpr = normal_style._element.get_or_add_rPr()
    normal_rfonts = normal_rpr.find(qn('w:rFonts'))
    if normal_rfonts is None:
        from docx.oxml import OxmlElement
        normal_rfonts = OxmlElement('w:rFonts')
        normal_rpr.append(normal_rfonts)
    normal_rfonts.set(qn('w:eastAsia'), '微软雅黑')

    navy = RGBColor(0x1E, 0x3A, 0x5F)
    muted = RGBColor(0x52, 0x60, 0x72)
    warn_color = RGBColor(0x9A, 0x34, 0x12)

    is_rt = str(profile_info.get('subject_type') or 'enterprise').strip().lower() == 'research_team'
    if is_rt:
        title_text = '科研团队有效可申报政策汇总报告' if applicable_only else '科研团队匹配政策汇总报告'
    else:
        title_text = '企业有效可申报政策汇总报告' if applicable_only else '企业匹配政策汇总报告'
    _add_styled_paragraph(doc, title_text, size_pt=18, bold=True, color=navy, space_after=6)
    _add_styled_paragraph(
        doc,
        f'免责声明：{EXPORT_DISCLAIMER}',
        size_pt=9,
        color=warn_color,
        space_after=8,
    )

    ent_name = str(profile_info.get('name') or ('未命名科研团队' if is_rt else '未命名企业'))
    region_label = str(profile_info.get('region_name') or '未标注')
    industry_label = str(profile_info.get('industry_name') or '未标注')
    scale_label = str(profile_info.get('scale') or '未标注')
    policy_types = '、'.join(profile_info.get('policy_types') or []) or '未限定'
    qualifications = '、'.join(profile_info.get('qualifications') or []) or '未填写'
    tier_text = '、'.join(TIER_LABELS[t] for t in selected_tiers)
    scope_text = '仅有效期内可申请政策' if applicable_only else '包含已关闭或非现行政策'
    if keyword:
        scope_text = f'{scope_text}；关键词筛选：{keyword}'

    if is_rt:
        rmeta = profile_info.get('research_meta') if isinstance(profile_info.get('research_meta'), dict) else {}
        inst = str(rmeta.get('institution') or ent_name).strip()
        leader_name = str(rmeta.get('leader_name') or '').strip()
        leader_title = str(rmeta.get('leader_title') or '').strip()
        leader_desc = ' / '.join(x for x in (leader_name, leader_title) if x) or '未标注'
        fields = '、'.join(str(x).strip() for x in (rmeta.get('research_fields') or []) if str(x).strip()) or '未标注'
        projects = '、'.join(str(x).strip() for x in (rmeta.get('prior_projects') or []) if str(x).strip()) or '未填写'
        collabs = '、'.join(str(x).strip() for x in (rmeta.get('collab_enterprises') or []) if str(x).strip()) or '暂无登记'
        sec_names = '、'.join(profile_info.get('secondary_region_names') or []) or '无'
        _add_styled_paragraph(doc, '一、高校/科研团队轻量画像与导出筛选口径', size_pt=13, bold=True, color=navy, space_before=4, space_after=4)
        meta_lines = [
            f'团队/主体名称：{ent_name}',
            f'依托高校/机构：{inst}    带头人及职称：{leader_desc}',
            f'主地区：{region_label}    协同地区：{sec_names}    所属领域：{industry_label}',
            f'核心研究方向：{fields}',
            f'代表性纵向项目：{projects}',
            f'产学研协同企业：{collabs}',
            f'关注政策类型：{policy_types}',
            f'导出基准日：{ref_date.isoformat()}    筛选口径：{scope_text}',
            f'包含匹配档位：{tier_text}    导出总篇数：{len(rows)} 篇',
        ]
    else:
        _add_styled_paragraph(doc, '一、企业轻量画像与导出筛选口径', size_pt=13, bold=True, color=navy, space_before=4, space_after=4)
        meta_lines = [
            f'企业名称：{ent_name}',
            f'所在地区：{region_label}    所属行业：{industry_label}    企业规模：{scale_label}',
            f'关注政策类型：{policy_types}',
            f'已有资质：{qualifications}',
            f'导出基准日：{ref_date.isoformat()}    筛选口径：{scope_text}',
            f'包含匹配档位：{tier_text}    导出总篇数：{len(rows)} 篇',
        ]
    for line in meta_lines:
        _add_styled_paragraph(doc, line, size_pt=10, space_after=2)

    _add_styled_paragraph(doc, '二、有效可申报政策总览表' if applicable_only else '二、匹配政策总览表', size_pt=13, bold=True, color=navy, space_before=8, space_after=4)

    table = doc.add_table(rows=1, cols=7)
    table.style = 'Table Grid'
    headers = ('序号', '政策标题', '发文机关', '文号', '匹配档位/分值', '截止日/剩余天数', '原文状态')
    hdr_cells = table.rows[0].cells
    for idx, label in enumerate(headers):
        hdr_cells[idx].text = ''
        p = hdr_cells[idx].paragraphs[0]
        r = p.add_run(label)
        _apply_cn_font(r, 9.5, bold=True, color=navy)

    for row in rows:
        cells = table.add_row().cells
        deadline_combo = (
            f"{row['deadline_text']}（{row['remaining_days']}）"
            if row['deadline_text'] != '—'
            else row['remaining_days']
        )
        values = (
            str(row['seq']),
            row['title'],
            row['issuer'],
            row['document_no'],
            f"{row['tier_label']}（{row['score']}）",
            deadline_combo,
            row['content_status_label'],
        )
        for idx, val in enumerate(values):
            cells[idx].text = ''
            p = cells[idx].paragraphs[0]
            r = p.add_run(val)
            _apply_cn_font(r, 9)

    _add_styled_paragraph(doc, '三、政策逐篇明细', size_pt=13, bold=True, color=navy, space_before=10, space_after=4)

    for row in rows:
        _add_styled_paragraph(
            doc,
            f"{row['seq']}. {row['title']}",
            size_pt=11.5,
            bold=True,
            color=navy,
            space_before=8,
            space_after=3,
        )
        _add_styled_paragraph(
            doc,
            (
                f"文号：{row['document_no']}  |  发文机关：{row['issuer']}  |  "
                f"适用地区：{row['region_label']}  |  政策类型：{row['policy_type']}"
            ),
            size_pt=9.5,
            color=muted,
            space_after=2,
        )
        _add_styled_paragraph(
            doc,
            (
                f"匹配结果：{row['tier_label']}（分值 {row['score']}）  |  "
                f"窗口状态：{row['window_status']}  |  原文状态：{row['content_status_label']}"
            ),
            size_pt=9.5,
            space_after=2,
        )
        _add_styled_paragraph(
            doc,
            (
                f"生效窗口：{row['effective_from_text']} 至 {row['effective_to_text']}  |  "
                f"申报截止日：{row['deadline_text']}（{row['remaining_days']}）"
            ),
            size_pt=9.5,
            space_after=3,
        )
        if row.get('application_mode_hint'):
            _add_styled_paragraph(
                doc,
                f"申报方式提示：{row['application_mode_hint']}",
                size_pt=9.5,
                bold=True,
                color=navy,
                space_after=2,
            )

        if row['match_reasons']:
            _add_styled_paragraph(doc, '匹配理由：', size_pt=10, bold=True, space_after=1)
            for reason in row['match_reasons']:
                _add_styled_paragraph(doc, f'• {reason}', size_pt=9.5, space_after=1)

        if row['conditions']:
            _add_styled_paragraph(doc, '关键适用条件摘要：', size_pt=10, bold=True, space_after=1)
            for cond_idx, cond_text in enumerate(row['conditions'], start=1):
                _add_styled_paragraph(doc, f'{cond_idx}) {cond_text}', size_pt=9.5, space_after=1)

        _add_styled_paragraph(doc, '已发布政策解读摘要：', size_pt=10, bold=True, space_after=1)
        if row['interp_sections']:
            for sec_name, sec_body in row['interp_sections']:
                _add_styled_paragraph(doc, f'【{sec_name}】{sec_body}', size_pt=9.5, space_after=1)
        else:
            _add_styled_paragraph(doc, row['interp_summary'], size_pt=9.5, color=muted, space_after=1)

        if row['source_url']:
            _add_styled_paragraph(doc, f"官方原文链接：{row['source_url']}", size_pt=9, color=muted, space_after=4)

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf.getvalue()


def _build_csv_bytes(rows: list[dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\r\n')
    writer.writerow(list(CSV_HEADERS))
    for row in rows:
        record = [
            row['seq'],
            row['title'],
            row['issuer'],
            row['document_no'],
            row['region_label'],
            row['policy_type'],
            row['tier_label'],
            row['score'],
            row['window_status'],
            row['deadline_text'],
            row['remaining_days'],
            row['effective_from_text'],
            row['effective_to_text'],
            row['content_status_label'],
            '；'.join(row['match_reasons']),
            row['interp_summary'],
            '；'.join(row['conditions']),
            row['source_url'],
            EXPORT_DISCLAIMER,
        ]
        writer.writerow([_sanitize_csv_cell(col) for col in record])
    return buf.getvalue().encode('utf-8-sig')


def export_enterprise_matches(
    session: Session,
    tenant_id: int,
    *,
    fmt: str = 'docx',
    profile_id: Optional[int] = None,
    as_of: Optional[date] = None,
    applicable_only: bool = True,
    tiers: Optional[list[str]] = None,
    policy_ids: Optional[list[str]] = None,
    keyword: Optional[str] = None,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """按企业与筛选口径生成批量政策导出字节流，并在同事务写入审计日志。"""
    tid = _require_tenant_id(tenant_id)
    clean_fmt = str(fmt or 'docx').strip().lower()
    if clean_fmt not in VALID_FORMATS:
        raise EnterpriseServiceError(422, 'invalid_format', '导出格式仅支持 docx 或 csv')

    if tiers is None:
        selected_tiers = list(DEFAULT_TIERS)
    else:
        if not isinstance(tiers, (list, tuple)):
            raise EnterpriseServiceError(422, 'invalid_tier', '匹配档位必须为数组')
        selected_tiers = []
        for raw_tier in tiers:
            if not isinstance(raw_tier, str):
                raise EnterpriseServiceError(422, 'invalid_tier', '匹配档位仅支持 strong、possible 或 low')
            t = raw_tier.strip().lower()
            if t not in VALID_TIERS:
                raise EnterpriseServiceError(422, 'invalid_tier', f'不支持的匹配档位：{raw_tier}')
            if t not in selected_tiers:
                selected_tiers.append(t)
        if not selected_tiers:
            raise EnterpriseServiceError(422, 'invalid_tier', '请至少选择一个匹配档位')

    pid_filter: Optional[set[str]] = None
    if policy_ids is not None:
        if not isinstance(policy_ids, (list, tuple)):
            raise EnterpriseServiceError(422, 'invalid_policy_ids', '勾选政策列表格式无效')
        cleaned_pids = {
            str(pid).strip()
            for pid in policy_ids
            if isinstance(pid, str) and str(pid).strip()
        }
        if cleaned_pids:
            pid_filter = cleaned_pids

    ref_date = as_of or date.today()
    clean_kw = (keyword or '').strip()
    clean_kw_lower = clean_kw.lower()

    ent, prof = _resolve_target_profile(session, tid, profile_id)
    ranked, _closed_excluded, _total_scanned = _compute_all_for_profile(
        session,
        ent,
        prof,
        as_of=ref_date,
        include_closed=not bool(applicable_only),
    )

    ranked_ids = [it['policy_id'] for it in ranked]
    policy_map: dict[str, Policy] = {}
    if ranked_ids:
        policy_rows = (
            session.query(Policy)
            .filter(Policy.policy_id.in_(ranked_ids))
            .all()
        )
        policy_map = {p.policy_id: p for p in policy_rows}

    selected_pairs: list[tuple[dict[str, Any], Policy]] = []
    tier_set = set(selected_tiers)
    for item in ranked:
        pol = policy_map.get(item['policy_id'])
        if pol is None:
            continue
        if applicable_only:
            if str(pol.status or '').strip() != 'active':
                continue
            if window_reason(pol, ref_date) is not None:
                continue
        if item.get('relevance') not in tier_set:
            continue
        if pid_filter is not None and pol.policy_id not in pid_filter:
            continue
        if clean_kw_lower:
            title_l = (pol.title or '').lower()
            issuer_l = (pol.issuer or '').lower()
            doc_l = (pol.document_no or '').lower()
            if (
                clean_kw_lower not in title_l
                and clean_kw_lower not in issuer_l
                and clean_kw_lower not in doc_l
            ):
                continue
        selected_pairs.append((item, pol))

    if not selected_pairs:
        raise EnterpriseServiceError(
            409,
            'no_exportable_policies',
            '当前筛选条件下暂无符合条件的政策，请尝试勾选「较低相关」或关闭「仅导出有效期内可申请」',
        )

    selected_pids = [pol.policy_id for _, pol in selected_pairs]

    cond_rows = (
        session.query(PolicyCondition)
        .filter(PolicyCondition.policy_id.in_(selected_pids))
        .order_by(PolicyCondition.gold_id.asc())
        .all()
    )
    cond_map: dict[str, list[PolicyCondition]] = {}
    for cond in cond_rows:
        cond_map.setdefault(cond.policy_id, []).append(cond)

    interp_rows = (
        session.query(PolicyInterpretation)
        .filter(
            PolicyInterpretation.tenant_id == tid,
            PolicyInterpretation.enterprise_id == ent.id,
            PolicyInterpretation.policy_id.in_(selected_pids),
            PolicyInterpretation.status == 'published',
            PolicyInterpretation.is_current.is_(True),
        )
        .all()
    )
    interp_map = {row.policy_id: row for row in interp_rows}

    region_map = dict_svc.get_region_map(session)
    profile_info = _profile_summary(session, ent, prof)
    rmeta = profile_info.get('research_meta') if isinstance(profile_info.get('research_meta'), dict) else {}
    sec_names: list[str] = []
    for raw_rc in (rmeta.get('secondary_regions') or []):
        rc = str(raw_rc or '').strip()
        nm = region_map.get(rc)
        if nm and nm not in sec_names:
            sec_names.append(nm)
    profile_info['secondary_region_names'] = sec_names

    export_rows: list[dict[str, Any]] = []
    for idx, (item, pol) in enumerate(selected_pairs, start=1):
        content_status = str(pol.content_status or item.get('content_status') or 'link_only').strip()
        region_label = _resolve_region_label(pol, item, region_map)
        interp_sections, interp_summary = _extract_interpretation_summary(
            interp_map.get(pol.policy_id),
            content_status,
        )
        export_rows.append({
            'seq': idx,
            'title': str(pol.title or '').strip() or '未命名政策',
            'issuer': str(pol.issuer or '').strip() or '—',
            'document_no': str(pol.document_no or '').strip() or '—',
            'region_label': region_label,
            'policy_type': str(pol.policy_type or '').strip() or '—',
            'tier_label': TIER_LABELS.get(str(item.get('relevance') or ''), '相关'),
            'score': _format_score(item.get('score')),
            'window_status': _window_status_label(pol, ref_date),
            'deadline_text': _format_date(pol.deadline),
            'remaining_days': _remaining_days_label(pol.deadline, ref_date),
            'effective_from_text': _format_date(pol.effective_from),
            'effective_to_text': _format_date(pol.effective_to),
            'content_status_label': _content_status_label(content_status),
            'application_mode_hint': item.get('application_mode_hint'),
            'match_reasons': _clean_match_reasons(
                list(item.get('match_reasons') or []),
                str(pol.region_code or '').strip(),
                region_label,
            ),
            'interp_sections': interp_sections,
            'interp_summary': interp_summary,
            'conditions': _extract_conditions_summary(cond_map.get(pol.policy_id, [])),
            'source_url': _safe_http_url(pol.source_url),
        })

    if clean_fmt == 'docx':
        content_bytes = _build_docx_bytes(
            profile_info=profile_info,
            ref_date=ref_date,
            applicable_only=bool(applicable_only),
            selected_tiers=selected_tiers,
            keyword=clean_kw,
            rows=export_rows,
        )
        media_type = DOCX_MEDIA_TYPE
    else:
        content_bytes = _build_csv_bytes(export_rows)
        media_type = CSV_MEDIA_TYPE

    content_disposition = build_content_disposition(
        ent.name,
        ref_date,
        clean_fmt,
        applicable_only=bool(applicable_only),
        subject_type=(ent.subject_type or 'enterprise'),
    )

    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'system'),
        role=str((actor or {}).get('role') or 'system'),
        tenant_id=tid,
        category='user_operation',
        action='matches_batch_export',
        target=f'enterprise:{ent.id}',
        detail=(
            f'format={clean_fmt}, as_of={ref_date.isoformat()}, '
            f'applicable_only={bool(applicable_only)}, '
            f'tiers={",".join(selected_tiers)}, count={len(export_rows)}'
        ),
        created_at=datetime.now(),
    ))
    session.flush()

    return {
        'content': content_bytes,
        'media_type': media_type,
        'content_disposition': content_disposition,
        'export_count': len(export_rows),
        'format': clean_fmt,
        'as_of': ref_date.isoformat(),
        'enterprise_id': ent.id,
        'enterprise_name': ent.name,
    }
