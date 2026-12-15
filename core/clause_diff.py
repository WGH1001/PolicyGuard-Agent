# -*- coding: utf-8 -*-
"""C7 · 纯 Python 确定性条款级新旧版本比对引擎（0-Token）。

铁律：
1. 仅基于 PolicyClause.text 与 difflib.SequenceMatcher 做确定性字面差异对比；
2. 非现行侧必须显式携带 [状态:<status>] 标记；
3. 无可比版本时诚实返回 has_diff=False，严禁编造差异；
4. 严禁输出法律优先级或资格适用裁决结论。
"""
from __future__ import annotations

from datetime import date, datetime
import difflib
import re
from typing import Any, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from backend.models import Policy, PolicyClause

DIFF_DISCLAIMER = '本对照仅展示两版政策原文条款的确定性字面差异，不构成法律优先级裁决或适用资格结论。'
_WHITESPACE_RE = re.compile(r'\s+')


class ClauseDiffError(Exception):
    """条款差异计算异常（携带稳定错误码）。"""

    def __init__(self, status_code: int, code: str, message: str):
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(message)


def _norm_text(raw: str | None) -> str:
    return _WHITESPACE_RE.sub('', raw or '').strip()


def _clean_status(raw: str | None) -> str:
    return (raw or '').strip() or 'active'


def _status_marker(status: str) -> Optional[str]:
    return f'[状态:{status}]' if status != 'active' else None


def _inline_spans(old_text: str, new_text: str) -> list[dict[str, str]]:
    """生成行内字符级增删改片段（保留原始字符）。"""
    matcher = difflib.SequenceMatcher(None, old_text, new_text, autojunk=False)
    spans: list[dict[str, str]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        spans.append({
            'op': tag,  # equal | delete | insert | replace
            'old': old_text[i1:i2],
            'new': new_text[j1:j2],
        })
    return spans


def _policy_sort_key(pol: Policy) -> tuple[date, date, datetime, str]:
    return (
        pol.published_at or date.min,
        pol.effective_from or date.min,
        pol.created_at or datetime.min,
        pol.policy_id,
    )


def _policy_meta(pol: Policy) -> dict[str, Any]:
    st = _clean_status(pol.status)
    return {
        'policy_id': pol.policy_id,
        'title': pol.title,
        'document_no': pol.document_no,
        'issuer': pol.issuer,
        'status': st,
        'status_marker': _status_marker(st),
        'published_at': pol.published_at.isoformat() if pol.published_at else None,
        'effective_from': pol.effective_from.isoformat() if pol.effective_from else None,
        'source_url': pol.source_url,
    }


def _clause_side(pol: Policy, cl: Optional[PolicyClause]) -> Optional[dict[str, Any]]:
    if cl is None:
        return None
    st = _clean_status(pol.status)
    return {
        'clause_id': cl.clause_id,
        'clause_seq': int(cl.seq),
        'clause_no': cl.clause_no or f'原文段 {cl.seq}',
        'char_start': int(cl.char_start),
        'char_end': int(cl.char_end),
        'text': cl.text,
        'source_url': pol.source_url,
        'status': st,
        'status_marker': _status_marker(st),
    }


def _pick_pair_order(base: Policy, other: Policy) -> tuple[Policy, Policy]:
    """确定旧版在前、新版在后。"""
    if base.revision_of == other.policy_id or base.supersedes == other.policy_id:
        return other, base
    if other.revision_of == base.policy_id or other.supersedes == base.policy_id:
        return base, other
    if _policy_sort_key(other) < _policy_sort_key(base):
        return other, base
    return base, other


def find_related_version_policies(session: Session, policy: Policy) -> list[Policy]:
    """查找与指定政策通过 revision_of / supersedes 关联的其他政策。"""
    related: list[Policy] = []
    seen: set[str] = {policy.policy_id}

    forward_ids = [
        pid.strip()
        for pid in (policy.supersedes, policy.revision_of)
        if isinstance(pid, str) and pid.strip() and pid.strip() != policy.policy_id
    ]
    if forward_ids:
        rows = session.query(Policy).filter(Policy.policy_id.in_(forward_ids)).all()
        by_id = {r.policy_id: r for r in rows}
        for fid in forward_ids:
            if fid in by_id and fid not in seen:
                seen.add(fid)
                related.append(by_id[fid])

    reverse_rows = (
        session.query(Policy)
        .filter(
            or_(
                Policy.revision_of == policy.policy_id,
                Policy.supersedes == policy.policy_id,
            )
        )
        .order_by(Policy.published_at.desc(), Policy.policy_id.asc())
        .all()
    )
    for row in reverse_rows:
        if row.policy_id not in seen:
            seen.add(row.policy_id)
            related.append(row)

    return related


def compute_clause_diff(
    session: Session,
    policy_id: str,
    *,
    compare_to: Optional[str] = None,
) -> dict[str, Any]:
    """计算两版政策的确定性条款级差异（不依赖激活画像）。"""
    clean_pid = (policy_id or '').strip()
    base = session.get(Policy, clean_pid) if clean_pid else None
    if base is None:
        raise ClauseDiffError(404, 'policy_not_found', '未找到指定的政策文件')

    clean_cmp = (compare_to or '').strip() if compare_to else ''
    other: Optional[Policy] = None
    if clean_cmp:
        other = session.get(Policy, clean_cmp)
        if other is None:
            raise ClauseDiffError(404, 'policy_not_found', '未找到待对照的目标政策文件')
        if other.policy_id == base.policy_id:
            other = None
    else:
        related = find_related_version_policies(session, base)
        if related:
            other = related[0]

    if other is None:
        return {
            'policy_id': base.policy_id,
            'has_diff': False,
            'message': '库内暂无该政策关联的新旧版本对照原文',
            'old_policy': None,
            'new_policy': None,
            'summary': {'unchanged': 0, 'modified': 0, 'added': 0, 'removed': 0, 'total': 0},
            'diff_items': [],
            'disclaimer': DIFF_DISCLAIMER,
        }

    old_pol, new_pol = _pick_pair_order(base, other)

    old_clauses = (
        session.query(PolicyClause)
        .filter(PolicyClause.policy_id == old_pol.policy_id)
        .order_by(PolicyClause.seq.asc())
        .all()
    )
    new_clauses = (
        session.query(PolicyClause)
        .filter(PolicyClause.policy_id == new_pol.policy_id)
        .order_by(PolicyClause.seq.asc())
        .all()
    )

    old_norms = [_norm_text(c.text) for c in old_clauses]
    new_norms = [_norm_text(c.text) for c in new_clauses]

    matcher = difflib.SequenceMatcher(None, old_norms, new_norms, autojunk=False)
    diff_items: list[dict[str, Any]] = []
    counts = {'unchanged': 0, 'modified': 0, 'added': 0, 'removed': 0}

    def _emit(change_type: str, old_cl: Optional[PolicyClause], new_cl: Optional[PolicyClause], spans: list[dict[str, str]]) -> None:
        counts[change_type] += 1
        diff_items.append({
            'index': len(diff_items) + 1,
            'change_type': change_type,
            'old_clause': _clause_side(old_pol, old_cl),
            'new_clause': _clause_side(new_pol, new_cl),
            'inline_spans': spans,
        })

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'equal':
            for oc, nc in zip(old_clauses[i1:i2], new_clauses[j1:j2]):
                _emit('unchanged', oc, nc, [])
        elif tag == 'delete':
            for oc in old_clauses[i1:i2]:
                _emit('removed', oc, None, [{'op': 'delete', 'old': oc.text, 'new': ''}])
        elif tag == 'insert':
            for nc in new_clauses[j1:j2]:
                _emit('added', None, nc, [{'op': 'insert', 'old': '', 'new': nc.text}])
        elif tag == 'replace':
            old_slice = old_clauses[i1:i2]
            new_slice = new_clauses[j1:j2]
            old_n = old_norms[i1:i2]
            new_n = new_norms[j1:j2]
            nj = 0
            for idx_o, oc in enumerate(old_slice):
                best_j: Optional[int] = None
                best_ratio = 0.0
                for idx_n in range(nj, len(new_slice)):
                    ratio = difflib.SequenceMatcher(None, old_n[idx_o], new_n[idx_n], autojunk=False).ratio()
                    if ratio > best_ratio:
                        best_ratio = ratio
                        best_j = idx_n
                if best_j is not None and best_ratio >= 0.5:
                    for extra_n in range(nj, best_j):
                        nc_add = new_slice[extra_n]
                        _emit('added', None, nc_add, [{'op': 'insert', 'old': '', 'new': nc_add.text}])
                    nc = new_slice[best_j]
                    _emit('modified', oc, nc, _inline_spans(oc.text, nc.text))
                    nj = best_j + 1
                else:
                    _emit('removed', oc, None, [{'op': 'delete', 'old': oc.text, 'new': ''}])
            for extra_n in range(nj, len(new_slice)):
                nc_add = new_slice[extra_n]
                _emit('added', None, nc_add, [{'op': 'insert', 'old': '', 'new': nc_add.text}])

    return {
        'policy_id': base.policy_id,
        'has_diff': True,
        'message': None,
        'old_policy': _policy_meta(old_pol),
        'new_policy': _policy_meta(new_pol),
        'summary': {**counts, 'total': len(diff_items)},
        'diff_items': diff_items,
        'disclaimer': DIFF_DISCLAIMER,
    }
