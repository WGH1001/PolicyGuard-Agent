# -*- coding: utf-8 -*-
"""C8 · 一页纸 A4 政策速递组装与纯 Python ISO/IEC 18004 QR SVG 编码器（0-Token、零外部依赖）。

铁律：
1. 仅读取 C5 已发布的 PolicyInterpretation（status='published', is_current=True），
   无解读 / pending_review / link_only 一律显式返回 status='absent'，严禁拼凑或调模型；
2. 不输出 clause_id / file_id / storage_key / model_env / model_name；
3. 内置标准 ISO/IEC 18004 Byte 模式 QR（Version 1–10，EC Level L，含 V7–V10 BCH 版本信息、
   多块标准交织与 8 掩码惩罚分选优）；超容量或非法协议安全降级返回 qr_data_uri=None；
4. 库模块严禁向标准输出打印调试信息。
"""
from __future__ import annotations

import base64
from datetime import date, datetime
import re
from typing import Any, Optional

from sqlalchemy.orm import Session

from backend.models import (
    Industry,
    Policy,
    PolicyInterpretation,
    PolicySelfCheck,
    Region,
)
from backend.services.enterprise import EnterpriseServiceError
from backend.services.interpretation import _resolve_target_profile

HANDOUT_DISCLAIMER = '本速递仅压缩展示已审核发布的政策解读要点，不构成申报资格认定，不承诺申报通过，不替代官方审核。'
FIXED_SECTIONS: tuple[str, ...] = ('一句话结论', '谁可能受影响', '关键条件与时间', '下一步建议', '原文出处')
_SAFE_URL_RE = re.compile(r'^https?://[^\s\x00-\x1f\x7f]+$', re.IGNORECASE)

# ── ISO/IEC 18004 QR Code (Byte Mode, EC Level L, Version 1–10) ──────────────

# (ec_per_block, g1_blocks, g1_data_cw, g2_blocks, g2_data_cw)
_EC_L_SPECS: dict[int, tuple[int, int, int, int, int]] = {
    1: (7, 1, 19, 0, 0),
    2: (10, 1, 34, 0, 0),
    3: (15, 1, 55, 0, 0),
    4: (20, 1, 80, 0, 0),
    5: (26, 1, 108, 0, 0),
    6: (18, 2, 68, 0, 0),
    7: (20, 2, 78, 0, 0),
    8: (24, 2, 97, 0, 0),
    9: (30, 2, 116, 0, 0),
    10: (18, 2, 68, 2, 69),
}

_ALIGNMENT_CENTERS: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
}

_REMAINDER_BITS: dict[int, int] = {
    1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0, 9: 0, 10: 0,
}

# GF(256) with primitive polynomial x^8 + x^4 + x^3 + x^2 + 1 (0x11D)
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_encode_block(data: list[int], ec_count: int) -> list[int]:
    gen = _rs_generator_poly(ec_count)
    buf = list(data) + [0] * ec_count
    for i in range(len(data)):
        factor = buf[i]
        if factor != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], factor)
    return buf[len(data):]


def _format_info_bits(mask: int, ec_level_bits: int = 0b01) -> int:
    """ISO/IEC 18004 BCH(15,5) format information with mask 0x5412."""
    data = (ec_level_bits << 3) | (mask & 0b111)
    rem = data << 10
    gen = 0b10100110111  # 0x537
    for i in range(14, 9, -1):
        if (rem >> i) & 1:
            rem ^= gen << (i - 10)
    return ((data << 10) | rem) ^ 0x5412


def _version_info_bits(version: int) -> int:
    """ISO/IEC 18004 BCH(18,6) version information (used for Version >= 7)."""
    rem = version << 12
    gen = 0b1111100100101  # 0x1F25
    for i in range(17, 11, -1):
        if (rem >> i) & 1:
            rem ^= gen << (i - 12)
    return (version << 12) | rem


def _select_version_byte_l(byte_len: int) -> Optional[int]:
    for ver in range(1, 11):
        _ec, g1b, g1d, g2b, g2d = _EC_L_SPECS[ver]
        total_data_bits = (g1b * g1d + g2b * g2d) * 8
        count_bits = 8 if ver <= 9 else 16
        # 4-bit mode (0100) + count_bits + data bits
        needed = 4 + count_bits + byte_len * 8
        if needed <= total_data_bits:
            return ver
    return None


def _encode_data_codewords(payload: bytes, version: int) -> list[int]:
    _ec, g1b, g1d, g2b, g2d = _EC_L_SPECS[version]
    total_data_cw = g1b * g1d + g2b * g2d
    count_bits = 8 if version <= 9 else 16

    bits: list[int] = []

    def _append_bits(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    _append_bits(0b0100, 4)  # Byte mode indicator
    _append_bits(len(payload), count_bits)
    for b in payload:
        _append_bits(b, 8)

    # Terminator (up to 4 zero bits)
    max_bits = total_data_cw * 8
    term_len = min(4, max_bits - len(bits))
    for _ in range(term_len):
        bits.append(0)

    # Pad to byte boundary
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords: list[int] = []
    for i in range(0, len(bits), 8):
        byte_val = 0
        for b in bits[i:i + 8]:
            byte_val = (byte_val << 1) | b
        codewords.append(byte_val)

    pad_cycle = (0xEC, 0x11)
    idx = 0
    while len(codewords) < total_data_cw:
        codewords.append(pad_cycle[idx % 2])
        idx += 1
    return codewords


def _interleave_codewords(data_cw: list[int], version: int) -> list[int]:
    ec_len, g1b, g1d, g2b, g2d = _EC_L_SPECS[version]
    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    pos = 0
    for _ in range(g1b):
        blk = data_cw[pos:pos + g1d]
        pos += g1d
        data_blocks.append(blk)
        ec_blocks.append(_rs_encode_block(blk, ec_len))
    for _ in range(g2b):
        blk = data_cw[pos:pos + g2d]
        pos += g2d
        data_blocks.append(blk)
        ec_blocks.append(_rs_encode_block(blk, ec_len))

    out: list[int] = []
    max_data = max(len(b) for b in data_blocks)
    for i in range(max_data):
        for blk in data_blocks:
            if i < len(blk):
                out.append(blk[i])
    for i in range(ec_len):
        for blk in ec_blocks:
            out.append(blk[i])
    return out


def _mask_bit(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2 + (r * c) % 3) % 2) == 0
    return (((r + c) % 2 + (r * c) % 3) % 2) == 0


def _build_base_matrix(version: int) -> tuple[list[list[int]], list[list[bool]]]:
    size = 17 + 4 * version
    mat = [[0] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def _set_fn(r: int, c: int, val: int) -> None:
        mat[r][c] = 1 if val else 0
        reserved[r][c] = True

    def _place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if 0 <= dr <= 6 and 0 <= dc <= 6:
                    on_border = dr in (0, 6) or dc in (0, 6)
                    in_center = 2 <= dr <= 4 and 2 <= dc <= 4
                    _set_fn(r, c, 1 if (on_border or in_center) else 0)
                else:
                    _set_fn(r, c, 0)

    _place_finder(0, 0)
    _place_finder(0, size - 7)
    _place_finder(size - 7, 0)

    # Alignment patterns
    centers = _ALIGNMENT_CENTERS[version]
    for ar in centers:
        for ac in centers:
            if (ar < 9 and ac < 9) or (ar < 9 and ac > size - 10) or (ar > size - 10 and ac < 9):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dist = max(abs(dr), abs(dc))
                    _set_fn(ar + dr, ac + dc, 1 if dist in (0, 2) else 0)

    # Timing patterns
    for i in range(8, size - 8):
        val = 1 if (i % 2 == 0) else 0
        if not reserved[6][i]:
            _set_fn(6, i, val)
        if not reserved[i][6]:
            _set_fn(i, 6, val)

    # Dark module
    _set_fn(size - 8, 8, 1)

    # Reserve format info modules
    for c in range(0, 9):
        if not reserved[8][c]:
            reserved[8][c] = True
    for r in range(0, 8):
        if not reserved[r][8]:
            reserved[r][8] = True
    for r in range(size - 7, size):
        reserved[r][8] = True
    for c in range(size - 8, size):
        reserved[8][c] = True

    # Version info modules (V7–V10)
    if version >= 7:
        vinfo = _version_info_bits(version)
        for i in range(6):
            for j in range(3):
                bit = (vinfo >> (i * 3 + j)) & 1
                _set_fn(size - 11 + j, i, bit)
                _set_fn(i, size - 11 + j, bit)

    return mat, reserved


def _place_format_info(mat: list[list[int]], mask: int) -> None:
    size = len(mat)
    fmt = _format_info_bits(mask, 0b01)
    # Copy 1
    tl_coords = (
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5),
        (8, 7), (8, 8), (7, 8),
        (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    )
    for idx, (r, c) in enumerate(tl_coords):
        mat[r][c] = (fmt >> (14 - idx)) & 1
    # Copy 2
    for idx in range(7):
        mat[size - 1 - idx][8] = (fmt >> (14 - idx)) & 1
    for idx in range(8):
        mat[8][size - 8 + idx] = (fmt >> (7 - idx)) & 1


def _place_data_bits(mat: list[list[int]], reserved: list[list[bool]], stream_bits: list[int]) -> None:
    size = len(mat)
    bit_idx = 0
    total_bits = len(stream_bits)
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not reserved[r][c]:
                    mat[r][c] = stream_bits[bit_idx] if bit_idx < total_bits else 0
                    bit_idx += 1
        col -= 2
        upward = not upward


def _penalty_score(mat: list[list[int]]) -> int:
    size = len(mat)
    score = 0

    def _line_penalty(line: list[int]) -> int:
        p = 0
        run_val = line[0]
        run_len = 1
        for v in line[1:]:
            if v == run_val:
                run_len += 1
            else:
                if run_len >= 5:
                    p += 3 + (run_len - 5)
                run_val = v
                run_len = 1
        if run_len >= 5:
            p += 3 + (run_len - 5)
        # Rule 3: finder-like pattern
        pat_a = (1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0)
        pat_b = (0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1)
        for i in range(size - 10):
            seg = tuple(line[i:i + 11])
            if seg == pat_a or seg == pat_b:
                p += 40
        return p

    # Rules 1 & 3
    for r in range(size):
        score += _line_penalty(mat[r])
    for c in range(size):
        score += _line_penalty([mat[r][c] for r in range(size)])

    # Rule 2: 2x2 blocks
    for r in range(size - 1):
        for c in range(size - 1):
            v = mat[r][c]
            if v == mat[r][c + 1] == mat[r + 1][c] == mat[r + 1][c + 1]:
                score += 3

    # Rule 4: dark ratio balance
    dark = sum(sum(row) for row in mat)
    pct = (dark * 100) / (size * size)
    score += int(abs(pct - 50) // 5) * 10
    return score


def encode_qr_matrix(text: str) -> tuple[int, list[list[int]]]:
    """将文本编码为标准 ISO/IEC 18004 QR 矩阵（Byte 模式, EC L, V1–V10）。"""
    payload = (text or '').encode('utf-8')
    version = _select_version_byte_l(len(payload))
    if version is None:
        raise ValueError(f'qr_capacity_exceeded:{len(payload)}')

    data_cw = _encode_data_codewords(payload, version)
    final_cw = _interleave_codewords(data_cw, version)
    stream_bits: list[int] = []
    for cw in final_cw:
        for shift in range(7, -1, -1):
            stream_bits.append((cw >> shift) & 1)
    stream_bits.extend([0] * _REMAINDER_BITS[version])

    base_mat, reserved = _build_base_matrix(version)
    _place_data_bits(base_mat, reserved, stream_bits)
    size = len(base_mat)

    best_mat: Optional[list[list[int]]] = None
    best_score: Optional[int] = None
    for mask in range(8):
        cand = [row[:] for row in base_mat]
        for r in range(size):
            for c in range(size):
                if not reserved[r][c] and _mask_bit(mask, r, c):
                    cand[r][c] ^= 1
        _place_format_info(cand, mask)
        sc = _penalty_score(cand)
        if best_score is None or sc < best_score:
            best_score = sc
            best_mat = cand

    assert best_mat is not None
    return version, best_mat


def render_qr_svg(mat: list[list[int]], *, quiet_zone: int = 4) -> str:
    """将 QR 矩阵渲染为紧凑、打印锐利的标准 SVG 字符串。"""
    size = len(mat)
    total = size + quiet_zone * 2
    path_parts: list[str] = []
    for r, row in enumerate(mat):
        for c, val in enumerate(row):
            if val:
                path_parts.append(f'M{c + quiet_zone},{r + quiet_zone}h1v1h-1z')
    d_attr = ''.join(path_parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'width="{total * 4}" height="{total * 4}" shape-rendering="crispEdges">'
        f'<rect width="100%" height="100%" fill="#ffffff"/>'
        f'<path d="{d_attr}" fill="#0f172a"/>'
        f'</svg>'
    )


def generate_qr_svg_data_uri(url: Optional[str]) -> Optional[str]:
    """安全生成官方外链的离线内联 QR SVG Data URI（超容量或非法协议降级返回 None）。"""
    if not url or not isinstance(url, str):
        return None
    cleaned = url.strip()
    if not _SAFE_URL_RE.fullmatch(cleaned):
        return None
    try:
        _ver, mat = encode_qr_matrix(cleaned)
        svg = render_qr_svg(mat)
        b64 = base64.b64encode(svg.encode('utf-8')).decode('ascii')
        return f'data:image/svg+xml;base64,{b64}'
    except Exception:
        return None


# ── 一页纸 A4 速递数据组装 ────────────────────────────────────────────────────

def _safe_url(raw: Optional[str]) -> Optional[str]:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    return cleaned if _SAFE_URL_RE.fullmatch(cleaned) else None


def _neutral_citation(item: dict[str, Any]) -> dict[str, Any]:
    """过滤内部 ID / 文件路径，仅保留打印页所需中性出处字段。"""
    pol_st = str(item.get('policy_status') or 'active').strip() or 'active'
    return {
        'section': str(item.get('section') or ''),
        'clause_seq': item.get('clause_seq'),
        'clause_no': item.get('clause_no') or (f"原文段 {item.get('clause_seq')}" if item.get('clause_seq') else '原文摘录'),
        'page_no': item.get('page_no'),
        'quote': str(item.get('quote') or ''),
        'source_url': _safe_url(item.get('source_url')),
        'policy_status': pol_st,
        'status_marker': f'[状态:{pol_st}]' if pol_st != 'active' else None,
    }


def _policy_header(pol: Policy) -> dict[str, Any]:
    pol_st = (pol.status or 'active').strip() or 'active'
    is_non_active = pol_st != 'active'
    return {
        'policy_id': pol.policy_id,
        'title': pol.title,
        'issuer': pol.issuer,
        'document_no': pol.document_no,
        'region_name': pol.region_name,
        'policy_type': pol.policy_type,
        'published_at': pol.published_at.isoformat() if pol.published_at else None,
        'effective_from': pol.effective_from.isoformat() if pol.effective_from else None,
        'effective_to': pol.effective_to.isoformat() if pol.effective_to else None,
        'deadline': pol.deadline.isoformat() if pol.deadline else None,
        'status': pol_st,
        'is_non_active': is_non_active,
        'status_marker': f'[状态:{pol_st}]' if is_non_active else None,
        'content_status': pol.content_status,
        'body_status_label': pol.body_status_label,
        'source_url': _safe_url(pol.source_url),
    }


_PUBLIC_RESEARCH_META_KEYS: tuple[str, ...] = (
    'institution',
    'leader_name',
    'leader_title',
    'research_fields',
    'academic_roles',
    'prior_projects',
    'awards',
    'collab_enterprises',
    'secondary_regions',
)
_BATCH_VALID_TIERS = frozenset({'strong', 'possible', 'low'})
_ABSENT_REASON_LABELS: dict[str, str] = {
    'link_only': '正文待补充（仅外链）',
    'pending_review': '待人工复核',
    'not_generated': '尚未生成已发布解读',
    'policy_not_found': '政策不存在',
}


def _safe_public_research_meta(session: Session, raw: Any) -> Optional[dict[str, Any]]:
    """仅提取公开白名单学术字段（零 PII），并将协同地区编码同步翻译为中文名称列表。"""
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    for key in _PUBLIC_RESEARCH_META_KEYS:
        val = raw.get(key)
        if isinstance(val, str):
            s = val.strip()
            if s:
                out[key] = s
        elif isinstance(val, list):
            cleaned = [str(x).strip() for x in val if isinstance(x, str) and str(x).strip()]
            if cleaned:
                out[key] = cleaned
    if out.get('secondary_regions'):
        sec_names: list[str] = []
        for rc in out['secondary_regions']:
            reg = session.get(Region, rc)
            nm = reg.region_name if reg is not None else None
            if nm and nm not in sec_names:
                sec_names.append(nm)
        if sec_names:
            out['secondary_region_names'] = sec_names
    return out or None


def _enterprise_summary(session: Session, ent, prof) -> dict[str, Any]:
    region_name = None
    if prof.region_code:
        reg = session.get(Region, prof.region_code)
        region_name = reg.region_name if reg else prof.region_code
    industry_name = None
    if prof.industry_code:
        ind = session.get(Industry, prof.industry_code)
        industry_name = ind.industry_name if ind else prof.industry_code
    subject_type = str(getattr(ent, 'subject_type', None) or 'enterprise').strip() or 'enterprise'
    research_meta = (
        _safe_public_research_meta(session, getattr(prof, 'research_meta', None))
        if subject_type == 'research_team'
        else None
    )
    return {
        'name': ent.name,
        'subject_type': subject_type,
        'region_name': region_name,
        'industry_name': industry_name,
        'scale': prof.scale,
        'qualifications': list(prof.qualifications or []),
        'research_meta': research_meta,
    }


def _self_check_gaps(session: Session, tenant_id: int, enterprise_id: int, policy_id: str) -> Optional[dict[str, Any]]:
    row = (
        session.query(PolicySelfCheck)
        .filter(
            PolicySelfCheck.tenant_id == int(tenant_id),
            PolicySelfCheck.enterprise_id == int(enterprise_id),
            PolicySelfCheck.policy_id == policy_id,
        )
        .order_by(PolicySelfCheck.id.desc())
        .first()
    )
    if row is None:
        return None

    def _clean_gap(it: dict[str, Any]) -> dict[str, Any]:
        return {
            'article_locator': it.get('article_locator') or it.get('clause_no') or '适用条件',
            'clause_no': it.get('clause_no'),
            'quote': str(it.get('quote') or ''),
            'threshold_raw': it.get('threshold_raw'),
            'threshold_unit': it.get('threshold_unit'),
        }

    no_list = [_clean_gap(x) for x in (row.missing or []) if isinstance(x, dict)]
    unc_list = [_clean_gap(x) for x in (row.uncertain_items or []) if isinstance(x, dict)]
    return {
        'version_no': int(row.version_no or 1),
        'no_items': no_list,
        'uncertain_items': unc_list,
        'note': row.note,
        'updated_at': row.created_at.isoformat() if row.created_at else None,
    }


def list_available_handouts(
    session: Session,
    tenant_id: int,
    *,
    profile_id: Optional[int] = None,
) -> dict[str, Any]:
    """返回当前租户+激活企业下已有 published 解读的政策简要列表。"""
    tid = int(tenant_id)
    ent, _prof = _resolve_target_profile(session, tid, profile_id=profile_id, require_confirmed=True)

    rows = (
        session.query(PolicyInterpretation, Policy)
        .join(Policy, Policy.policy_id == PolicyInterpretation.policy_id)
        .filter(
            PolicyInterpretation.tenant_id == tid,
            PolicyInterpretation.enterprise_id == ent.id,
            PolicyInterpretation.is_current.is_(True),
            PolicyInterpretation.status == 'published',
            Policy.content_status == 'full_text',
        )
        .order_by(PolicyInterpretation.published_at.desc(), PolicyInterpretation.id.desc())
        .all()
    )
    items = [
        {
            'policy_id': pol.policy_id,
            'title': pol.title,
            'issuer': pol.issuer,
            'document_no': pol.document_no,
            'status': (pol.status or 'active').strip() or 'active',
            'region_name': pol.region_name,
            'published_at': interp.published_at.isoformat() if interp.published_at else None,
        }
        for interp, pol in rows
    ]
    return {'enterprise_name': ent.name, 'items': items, 'total': len(items)}


def build_handout(
    session: Session,
    tenant_id: int,
    policy_id: str,
    *,
    profile_id: Optional[int] = None,
) -> dict[str, Any]:
    """组装一页纸 A4 速递数据（仅读 C5 published 解读，无则严格返回 status='absent'）。"""
    tid = int(tenant_id)
    ent, prof = _resolve_target_profile(session, tid, profile_id=profile_id, require_confirmed=True)

    clean_pid = (policy_id or '').strip()
    pol = session.get(Policy, clean_pid) if clean_pid else None
    if pol is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '未找到指定的政策文件')

    header = _policy_header(pol)
    ent_summary = _enterprise_summary(session, ent, prof)
    qr_uri = generate_qr_svg_data_uri(header['source_url'])
    generated_at = datetime.now().isoformat()

    if pol.content_status == 'link_only':
        return {
            'status': 'absent',
            'absent_reason': 'link_only',
            'message': '该政策正文待补充（仅外链），不提供一页纸解读速递',
            'policy': header,
            'enterprise': ent_summary,
            'sections': [],
            'citations': [],
            'self_check': None,
            'qr_data_uri': qr_uri,
            'published_at': None,
            'generated_at': generated_at,
            'disclaimer': HANDOUT_DISCLAIMER,
        }

    pub_interp = (
        session.query(PolicyInterpretation)
        .filter(
            PolicyInterpretation.tenant_id == tid,
            PolicyInterpretation.enterprise_id == ent.id,
            PolicyInterpretation.policy_id == pol.policy_id,
            PolicyInterpretation.is_current.is_(True),
            PolicyInterpretation.status == 'published',
        )
        .order_by(PolicyInterpretation.id.desc())
        .first()
    )

    if pub_interp is None:
        pending = (
            session.query(PolicyInterpretation.id)
            .filter(
                PolicyInterpretation.tenant_id == tid,
                PolicyInterpretation.enterprise_id == ent.id,
                PolicyInterpretation.policy_id == pol.policy_id,
                PolicyInterpretation.is_current.is_(True),
                PolicyInterpretation.status == 'pending_review',
            )
            .first()
        )
        return {
            'status': 'absent',
            'absent_reason': 'pending_review' if pending is not None else 'not_generated',
            'message': '暂无已发布解读，请先前往政策详情页生成并完成核验',
            'policy': header,
            'enterprise': ent_summary,
            'sections': [],
            'citations': [],
            'self_check': None,
            'qr_data_uri': qr_uri,
            'published_at': None,
            'generated_at': generated_at,
            'disclaimer': HANDOUT_DISCLAIMER,
        }

    raw_sections = pub_interp.sections if isinstance(pub_interp.sections, list) else []
    by_name = {
        str(s.get('section')): str(s.get('content') or '')
        for s in raw_sections
        if isinstance(s, dict)
    }
    ordered_sections = [
        {'section': name, 'content': by_name.get(name, '')}
        for name in FIXED_SECTIONS
    ]

    raw_cites = pub_interp.citations if isinstance(pub_interp.citations, list) else []
    clean_cites = [_neutral_citation(c) for c in raw_cites if isinstance(c, dict)]
    gaps = _self_check_gaps(session, tid, ent.id, pol.policy_id)

    return {
        'status': 'published',
        'absent_reason': None,
        'message': None,
        'policy': header,
        'enterprise': ent_summary,
        'sections': ordered_sections,
        'citations': clean_cites,
        'self_check': gaps,
        'qr_data_uri': qr_uri,
        'published_at': pub_interp.published_at.isoformat() if pub_interp.published_at else None,
        'generated_at': generated_at,
        'disclaimer': HANDOUT_DISCLAIMER,
    }


def build_batch_handouts(
    session: Session,
    tenant_id: int,
    *,
    policy_ids: Optional[list[str]] = None,
    profile_id: Optional[int] = None,
    as_of: Optional[date] = None,
    applicable_only: bool = True,
    tiers: Optional[list[str]] = None,
    keyword: Optional[str] = None,
) -> dict[str, Any]:
    """C9.18 · 批量组装一页纸速递：复用单页真相源，仅汇总已发布解读，未解读明确计入 skipped。"""
    tid = int(tenant_id)
    ent, prof = _resolve_target_profile(session, tid, profile_id=profile_id, require_confirmed=True)
    ent_summary = _enterprise_summary(session, ent, prof)

    target_pids: list[str] = []
    if policy_ids is not None:
        if not isinstance(policy_ids, (list, tuple)):
            raise EnterpriseServiceError(422, 'invalid_policy_ids', 'policy_ids 必须为字符串数组')
        seen: set[str] = set()
        for raw_pid in policy_ids:
            if not isinstance(raw_pid, str):
                continue
            pid = raw_pid.strip()
            if pid and pid not in seen:
                seen.add(pid)
                target_pids.append(pid)
    else:
        from backend.services.matching import _compute_all_for_profile
        from core.matching import window_reason

        if tiers is None:
            selected_tiers = ['strong', 'possible']
        else:
            if not isinstance(tiers, (list, tuple)):
                raise EnterpriseServiceError(422, 'invalid_tier', '匹配档位必须为数组')
            selected_tiers = []
            for raw_t in tiers:
                if not isinstance(raw_t, str):
                    raise EnterpriseServiceError(422, 'invalid_tier', '匹配档位仅支持 strong、possible 或 low')
                t = raw_t.strip().lower()
                if t not in _BATCH_VALID_TIERS:
                    raise EnterpriseServiceError(422, 'invalid_tier', f'不支持的匹配档位：{raw_t}')
                if t not in selected_tiers:
                    selected_tiers.append(t)
            if not selected_tiers:
                raise EnterpriseServiceError(422, 'invalid_tier', '请至少选择一个匹配档位')

        ref_date = as_of or date.today()
        clean_kw = (keyword or '').strip().lower()
        ranked, _closed_excluded, _total_scanned = _compute_all_for_profile(
            session,
            ent,
            prof,
            as_of=ref_date,
            include_closed=not bool(applicable_only),
        )
        ranked_ids = [it['policy_id'] for it in ranked]
        pol_map: dict[str, Policy] = {}
        if ranked_ids:
            pol_rows = session.query(Policy).filter(Policy.policy_id.in_(ranked_ids)).all()
            pol_map = {p.policy_id: p for p in pol_rows}

        for it in ranked:
            if str(it.get('relevance') or '') not in selected_tiers:
                continue
            pol = pol_map.get(it['policy_id'])
            if pol is None:
                continue
            if applicable_only:
                st = (pol.status or 'active').strip() or 'active'
                if st != 'active' or window_reason(pol, ref_date) is not None:
                    continue
            if clean_kw:
                hay = ' '.join([
                    str(pol.title or ''),
                    str(pol.issuer or ''),
                    str(pol.document_no or ''),
                ]).lower()
                if clean_kw not in hay:
                    continue
            target_pids.append(pol.policy_id)

    items: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for pid in target_pids:
        try:
            res = build_handout(session, tid, pid, profile_id=ent.id)
        except EnterpriseServiceError as exc:
            if exc.code == 'policy_not_found':
                skipped.append({
                    'policy_id': pid,
                    'title': '未找到政策',
                    'absent_reason': 'policy_not_found',
                    'reason_label': _ABSENT_REASON_LABELS['policy_not_found'],
                })
                continue
            raise
        if res['status'] == 'published':
            items.append(res)
        else:
            reason = str(res.get('absent_reason') or 'not_generated').strip() or 'not_generated'
            pol_hdr = res.get('policy') or {}
            skipped.append({
                'policy_id': pid,
                'title': str(pol_hdr.get('title') or '未命名政策'),
                'absent_reason': reason,
                'reason_label': _ABSENT_REASON_LABELS.get(reason, '尚未生成已发布解读'),
            })

    return {
        'enterprise': ent_summary,
        'items': items,
        'skipped': skipped,
        'total_requested': len(target_pids),
        'published_count': len(items),
        'skipped_count': len(skipped),
        'disclaimer': HANDOUT_DISCLAIMER,
    }
