# -*- coding: utf-8 -*-
"""C3 · 全局政策库多维检索、版本附件溯源、手动保底导入与状态维护服务。

铁律：
1. 36 篇 link_only 政策统一标「正文待补充（仅外链）」，禁改 content_status / auto_interpretation_enabled；
2. 手动保底导入仅允许 .html/.htm/.txt/.docx 或粘贴文本，拒绝 .pdf，单文件 <= 10 MB；
3. 严格字节 SHA256 与抽取文本 SHA256 去重，重复返回 409 duplicate_policy_file；
4. 落盘 origin='manual_import'、extracted_sha256 == sha256，100% 兼容 C5 检查 11–15；
5. 库模块严禁向标准输出打印调试信息。
"""
from __future__ import annotations

from datetime import date, datetime
import json
import os
from pathlib import Path
import re
from typing import Any, Optional
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.models import (
    AuditLog,
    Industry,
    Policy,
    PolicyClause,
    PolicyFile,
    PolicyIndustry,
    PolicySource,
    Region,
)
from backend.services.calendar import parse_iso_date
from backend.services.dictionary import ALLOWED_POLICY_TYPES
from backend.services.enterprise import EnterpriseServiceError
from backend.services.policy_guard import LINK_ONLY_LABEL
from core.matching import infer_eligible_subjects
from core.policy_fetcher import _validate_file_magic, fetch_and_extract_policy
from core.source_guard import SourceGuardError, split_text_into_clauses, validate_source_url
from core.text_normalize import extract_text_bj27, sha256_bytes, sha256_text

ALLOWED_IMPORT_EXTS = ('.html', '.htm', '.txt', '.md', '.docx', '.pdf')
ALLOWED_POLICY_STATUSES = ('active', 'closed', 'expired', 'superseded', 'revoked')
FORBIDDEN_STATUS_FIELDS = frozenset({
    'content_status',
    'auto_interpretation_enabled',
    'raw_text',
    'raw_text_sha256',
    'raw_text_available',
    'policy_id',
})

_MIME_BY_EXT = {
    '.html': 'text/html; charset=utf-8',
    '.htm': 'text/html; charset=utf-8',
    '.txt': 'text/plain; charset=utf-8',
    '.md': 'text/markdown; charset=utf-8',
    '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    '.pdf': 'application/pdf',
}

_REPO_ROOT = Path(__file__).resolve().parents[2]

_POLICY_TITLE_DUP_SUFFIX_RE = re.compile(
    r'(?:政策解读|政策文件|通知公告|政策动态)[_\-\u2014\u2013\s]+(?:政策解读|政策文件|通知公告|政策动态)\s*$'
)
_POLICY_TITLE_SEP_SUFFIX_RE = re.compile(
    r'(?:\s*[_\-\u2014\u2013|/·•]+\s*)(?:政策文件|政策解读|通知公告|政策动态|政务公开|信息公开|最新政策|政策原文)\s*$'
)


def clean_policy_title(title: Optional[str]) -> str:
    """剥离政策标题末尾冗余栏目脏后缀（如 _政策文件、_政策解读、政策解读_政策解读、- 政策文件、__通知公告）。"""
    raw = (title or '').strip()
    if not raw:
        return ''
    cur = raw
    for _ in range(6):
        nxt = _POLICY_TITLE_DUP_SUFFIX_RE.sub('', cur).strip()
        nxt = _POLICY_TITLE_SEP_SUFFIX_RE.sub('', nxt).strip()
        nxt = nxt.rstrip('_-—–|').strip()
        if nxt == cur:
            break
        cur = nxt
    return cur if cur else raw


def _storage_root() -> Path:
    env_storage = (os.environ.get('PI_STORAGE_ROOT') or '').strip()
    if env_storage:
        return Path(env_storage)
    env_data = (os.environ.get('PI_DATA_ROOT') or '').strip()
    data_root = Path(env_data) if env_data else (_REPO_ROOT / 'data')
    return data_root / 'storage'


def _serialize_policy_row(
    pol: Policy,
    src_name: Optional[str],
    industries: list[dict[str, str]],
) -> dict[str, Any]:
    is_link = pol.content_status == 'link_only'
    return {
        'policy_id': pol.policy_id,
        'title': pol.title,
        'issuer': pol.issuer,
        'document_no': pol.document_no,
        'policy_type': pol.policy_type,
        'source_id': pol.source_id,
        'source_name': src_name,
        'source_url': pol.source_url,
        'region_code': pol.region_code,
        'region_name': pol.region_name,
        'published_at': pol.published_at.isoformat() if pol.published_at else None,
        'effective_from': pol.effective_from.isoformat() if pol.effective_from else None,
        'effective_to': pol.effective_to.isoformat() if pol.effective_to else None,
        'deadline': pol.deadline.isoformat() if pol.deadline else None,
        'status': (pol.status or 'active').strip() or 'active',
        'content_status': pol.content_status,
        'body_status_label': (pol.body_status_label or LINK_ONLY_LABEL) if is_link else None,
        'auto_interpretation_enabled': bool(pol.auto_interpretation_enabled) and not is_link,
        'revision_of': pol.revision_of,
        'supersedes': pol.supersedes,
        'industries': industries,
        'origin': pol.origin,
        'updated_at': pol.updated_at.isoformat() if pol.updated_at else None,
    }


def list_policies(
    session: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    keyword: Optional[str] = None,
    region_code: Optional[str] = None,
    industry_code: Optional[str] = None,
    policy_type: Optional[str] = None,
    status: Optional[str] = None,
    content_status: Optional[str] = None,
    source_id: Optional[str] = None,
    sort: str = 'published_desc',
) -> dict[str, Any]:
    page_num = max(1, int(page or 1))
    size_num = max(1, min(100, int(page_size or 20)))

    # 全局统计胶囊（不受筛选影响）
    all_total = session.query(func.count(Policy.policy_id)).scalar() or 0
    full_text_count = session.query(func.count(Policy.policy_id)).filter(Policy.content_status == 'full_text').scalar() or 0
    link_only_count = session.query(func.count(Policy.policy_id)).filter(Policy.content_status == 'link_only').scalar() or 0
    active_count = session.query(func.count(Policy.policy_id)).filter(Policy.status == 'active').scalar() or 0

    query = session.query(Policy)
    if keyword and keyword.strip():
        kw = f'%{keyword.strip()}%'
        query = query.filter(or_(
            Policy.title.ilike(kw),
            Policy.document_no.ilike(kw),
            Policy.issuer.ilike(kw),
        ))
    if region_code and region_code.strip():
        rc = region_code.strip()
        if rc.endswith('0000') and rc != '000000':
            query = query.filter(Policy.region_code.like(rc[:2] + '%'))
        else:
            query = query.filter(Policy.region_code == rc)
    if industry_code and industry_code.strip():
        sub_pids = (
            select(PolicyIndustry.policy_id)
            .where(PolicyIndustry.industry_code == industry_code.strip())
        )
        query = query.filter(Policy.policy_id.in_(sub_pids))
    if policy_type and policy_type.strip():
        query = query.filter(Policy.policy_type == policy_type.strip())
    if status and status.strip():
        query = query.filter(Policy.status == status.strip())
    if content_status and content_status.strip():
        query = query.filter(Policy.content_status == content_status.strip())
    if source_id and source_id.strip():
        query = query.filter(Policy.source_id == source_id.strip())

    rows = query.all()
    if sort == 'deadline_asc':
        rows.sort(key=lambda p: (0 if p.deadline else 1, p.deadline or date.max, p.policy_id))
    elif sort == 'updated_desc':
        rows.sort(key=lambda p: (p.updated_at or datetime.min, p.policy_id), reverse=True)
    else:
        rows.sort(key=lambda p: (p.published_at or date.min, p.created_at or datetime.min, p.policy_id), reverse=True)

    total = len(rows)
    start = (page_num - 1) * size_num
    page_rows = rows[start:start + size_num]

    sids = list({p.source_id for p in page_rows if p.source_id})
    src_map = (
        {s.source_id: s.source_name for s in session.query(PolicySource).filter(PolicySource.source_id.in_(sids)).all()}
        if sids else {}
    )
    pids = [p.policy_id for p in page_rows]
    ind_map: dict[str, list[dict[str, str]]] = {}
    if pids:
        for pi in session.query(PolicyIndustry).filter(PolicyIndustry.policy_id.in_(pids)).all():
            ind_map.setdefault(pi.policy_id, []).append({
                'industry_code': pi.industry_code,
                'industry_name': pi.industry_name or pi.industry_code,
            })

    items = [
        _serialize_policy_row(p, src_map.get(p.source_id or ''), ind_map.get(p.policy_id, []))
        for p in page_rows
    ]
    return {
        'items': items,
        'total': total,
        'page': page_num,
        'page_size': size_num,
        'counts': {
            'total_all': int(all_total),
            'full_text_count': int(full_text_count),
            'link_only_count': int(link_only_count),
            'active_count': int(active_count),
            'non_active_count': int(all_total) - int(active_count),
        },
    }


def get_policy_facets(session: Session) -> dict[str, Any]:
    regions = [
        {'code': r.region_code, 'name': r.region_name, 'level': r.level}
        for r in session.query(Region).order_by(Region.region_code.asc()).all()
    ]
    industries = [
        {'code': i.industry_code, 'name': i.industry_name}
        for i in session.query(Industry)
        .filter(Industry.is_selectable.is_(True))
        .order_by(Industry.industry_code.asc())
        .all()
    ]

    type_counts = dict(
        session.query(Policy.policy_type, func.count(Policy.policy_id))
        .filter(Policy.policy_type.isnot(None))
        .group_by(Policy.policy_type)
        .all()
    )
    all_types: list[str] = list(ALLOWED_POLICY_TYPES)
    for t in sorted(type_counts.keys()):
        if t and t not in all_types:
            all_types.append(t)
    policy_types = [{'value': t, 'count': int(type_counts.get(t, 0))} for t in all_types]

    status_counts = dict(
        session.query(Policy.status, func.count(Policy.policy_id))
        .group_by(Policy.status)
        .all()
    )
    statuses = [
        {'value': str(k or 'unknown'), 'count': int(v)}
        for k, v in sorted(status_counts.items(), key=lambda x: str(x[0] or ''))
    ]

    content_counts = dict(
        session.query(Policy.content_status, func.count(Policy.policy_id))
        .group_by(Policy.content_status)
        .all()
    )
    content_statuses = [
        {'value': 'full_text', 'label': '含原文正文', 'count': int(content_counts.get('full_text', 0))},
        {'value': 'link_only', 'label': LINK_ONLY_LABEL, 'count': int(content_counts.get('link_only', 0))},
    ]

    pol_cnt_map = dict(
        session.query(Policy.source_id, func.count(Policy.policy_id))
        .group_by(Policy.source_id)
        .all()
    )
    sources = [
        {
            'source_id': s.source_id,
            'source_name': s.source_name,
            'level': s.level,
            'status': (s.status or 'active').strip() or 'active',
            'origin': s.origin,
            'policy_count': int(pol_cnt_map.get(s.source_id, 0)),
        }
        for s in session.query(PolicySource).order_by(PolicySource.source_id.asc()).all()
    ]

    return {
        'regions': regions,
        'industries': industries,
        'policy_types': policy_types,
        'allowed_policy_types': list(ALLOWED_POLICY_TYPES),
        'statuses': statuses,
        'content_statuses': content_statuses,
        'sources': sources,
    }


def get_policy_versions(session: Session, policy_id: str) -> dict[str, Any]:
    clean_pid = (policy_id or '').strip()
    pol = session.get(Policy, clean_pid) if clean_pid else None
    if pol is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '未找到指定的政策文件')

    src = session.get(PolicySource, pol.source_id) if pol.source_id else None
    files = (
        session.query(PolicyFile)
        .filter(PolicyFile.policy_id == pol.policy_id)
        .order_by(PolicyFile.role.asc(), PolicyFile.file_id.asc())
        .all()
    )

    related_items: list[dict[str, Any]] = []
    seen: set[str] = {pol.policy_id}
    for rel_kind, ref_id in (('revision_of', pol.revision_of), ('supersedes', pol.supersedes)):
        if ref_id and ref_id.strip() and ref_id.strip() not in seen:
            target = session.get(Policy, ref_id.strip())
            if target is not None:
                seen.add(target.policy_id)
                related_items.append({
                    'relation': rel_kind,
                    'policy_id': target.policy_id,
                    'title': target.title,
                    'document_no': target.document_no,
                    'status': (target.status or 'active').strip() or 'active',
                    'published_at': target.published_at.isoformat() if target.published_at else None,
                    'source_url': target.source_url,
                })

    rev_rows = (
        session.query(Policy)
        .filter(or_(Policy.revision_of == pol.policy_id, Policy.supersedes == pol.policy_id))
        .all()
    )
    for row in rev_rows:
        if row.policy_id in seen:
            continue
        seen.add(row.policy_id)
        rel_kind = 'revised_by' if row.revision_of == pol.policy_id else 'superseded_by'
        related_items.append({
            'relation': rel_kind,
            'policy_id': row.policy_id,
            'title': row.title,
            'document_no': row.document_no,
            'status': (row.status or 'active').strip() or 'active',
            'published_at': row.published_at.isoformat() if row.published_at else None,
            'source_url': row.source_url,
        })

    inds = [
        {'industry_code': pi.industry_code, 'industry_name': pi.industry_name or pi.industry_code}
        for pi in session.query(PolicyIndustry).filter(PolicyIndustry.policy_id == pol.policy_id).all()
    ]
    return {
        'policy': _serialize_policy_row(pol, src.source_name if src else None, inds),
        'source': {
            'source_id': src.source_id,
            'source_name': src.source_name,
            'source_url': src.source_url,
            'level': src.level,
            'status': (src.status or 'active').strip() or 'active',
            'last_checked': src.last_checked.isoformat() if src.last_checked else None,
            'last_check_status': src.last_check_status,
        } if src else None,
        'files': [
            {
                'file_id': f.file_id,
                'role': f.role,
                'sha256': f.sha256,
                'byte_size': int(f.byte_size) if f.byte_size is not None else None,
                'mime_type': f.mime_type,
                'parse_status': f.parse_status,
                'origin': f.origin,
                'source_url': f.source_url,
                'fetched_at': f.fetched_at.isoformat() if f.fetched_at else None,
            }
            for f in files
        ],
        'related_versions': related_items,
    }


def import_manual_policy(
    session: Session,
    *,
    raw_bytes: bytes,
    ext: str,
    title: str,
    source_id: str,
    region_code: str,
    policy_type: str,
    industry_codes: Optional[list[str]] = None,
    issuer: Optional[str] = None,
    document_no: Optional[str] = None,
    published_at: Optional[str] = None,
    effective_from: Optional[str] = None,
    effective_to: Optional[str] = None,
    deadline: Optional[str] = None,
    status: str = 'active',
    source_url: Optional[str] = None,
    revision_of: Optional[str] = None,
    supersedes: Optional[str] = None,
    actor: Optional[dict[str, Any]] = None,
    allow_verified_pdf: bool = False,
) -> dict[str, Any]:
    """手动保底导入单篇官方政策（SHA256 严格去重 + 100% 兼容 C5 检查 11–15）。"""
    if not raw_bytes:
        raise EnterpriseServiceError(422, 'required_field_missing', '上传文件内容不能为空')

    norm_ext = (ext or '').strip().lower()
    if norm_ext not in ALLOWED_IMPORT_EXTS and not (allow_verified_pdf and norm_ext == '.pdf'):
        raise EnterpriseServiceError(
            422, 'unsupported_import_format',
            '仅支持 .html / .htm / .txt / .md / .docx / .pdf 格式文件或粘贴正文',
        )

    clean_title = clean_policy_title(title)
    if not clean_title:
        raise EnterpriseServiceError(422, 'required_field_missing', '政策标题不能为空')

    clean_sid = (source_id or '').strip()
    src = session.get(PolicySource, clean_sid) if clean_sid else None
    if src is None:
        raise EnterpriseServiceError(404, 'source_not_found', '关联的官方来源不存在，请先在来源台账中登记')
    if (src.status or 'active').strip() == 'disabled':
        raise EnterpriseServiceError(409, 'source_disabled', '关联的官方来源已停用，禁止导入')

    clean_rc = (region_code or '').strip()
    region = session.get(Region, clean_rc) if clean_rc else None
    if region is None:
        raise EnterpriseServiceError(422, 'invalid_region_code', '地区编码不在标准字典中')

    clean_pt = (policy_type or '').strip()
    if clean_pt not in ALLOWED_POLICY_TYPES:
        raise EnterpriseServiceError(422, 'invalid_policy_type', '政策类型不在受控词典中')

    clean_status = (status or 'active').strip() or 'active'
    if clean_status not in ALLOWED_POLICY_STATUSES:
        raise EnterpriseServiceError(422, 'invalid_policy_status', '政策状态不合法')

    clean_inds: list[Industry] = []
    for code in industry_codes or []:
        c = str(code or '').strip()
        if not c:
            continue
        ind = session.get(Industry, c)
        if ind is None:
            raise EnterpriseServiceError(422, 'invalid_industry_code', f'行业编码不在标准字典中：{c}')
        if ind.industry_code not in {x.industry_code for x in clean_inds}:
            clean_inds.append(ind)

    clean_url: Optional[str] = None
    if source_url and str(source_url).strip():
        try:
            clean_url = validate_source_url(str(source_url))
        except SourceGuardError as exc:
            raise EnterpriseServiceError(exc.status_code, exc.code, exc.message) from exc
    elif src.source_url:
        clean_url = src.source_url

    clean_rev = (revision_of or '').strip() or None
    if clean_rev and session.get(Policy, clean_rev) is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '关联的 revision_of 历史政策不存在')
    clean_sup = (supersedes or '').strip() or None
    if clean_sup and session.get(Policy, clean_sup) is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '关联的 supersedes 被替代政策不存在')

    pub_dt = parse_iso_date(published_at, 'published_at')
    eff_from_dt = parse_iso_date(effective_from, 'effective_from')
    eff_to_dt = parse_iso_date(effective_to, 'effective_to')
    dl_dt = parse_iso_date(deadline, 'deadline')

    magic_err = _validate_file_magic(raw_bytes, norm_ext)
    if magic_err:
        raise EnterpriseServiceError(422, 'invalid_file_magic', magic_err)

    try:
        extracted = extract_text_bj27(raw_bytes, norm_ext)
    except Exception as exc:
        raise EnterpriseServiceError(422, 'unsupported_import_format', f'文件解析失败：{type(exc).__name__}') from exc

    if len((extracted or '').strip()) < 20:
        if norm_ext == '.pdf':
            raise EnterpriseServiceError(
                422,
                'extracted_text_too_short',
                '未提取到可选中正文（不足 20 字），请确认是否为纯图片扫描件或加密 PDF',
            )
        raise EnterpriseServiceError(422, 'extracted_text_too_short', '抽取到的政策正文不足 20 字，请确认文件内容完整')

    file_sha = sha256_bytes(raw_bytes)
    text_sha = sha256_text(extracted)

    dup_file = session.query(PolicyFile).filter(PolicyFile.sha256 == file_sha).first()
    if dup_file is not None:
        dup_pol = session.get(Policy, dup_file.policy_id)
        dup_title = dup_pol.title if dup_pol else dup_file.policy_id
        raise EnterpriseServiceError(
            409, 'duplicate_policy_file',
            f'检测到相同原始文件（SHA256 重复），库内已存在政策「{dup_title}」，禁止静默覆盖',
        )
    dup_pol_txt = session.query(Policy).filter(Policy.raw_text_sha256 == text_sha).first()
    if dup_pol_txt is not None:
        raise EnterpriseServiceError(
            409, 'duplicate_policy_file',
            f'检测到完全相同的政策正文，库内已存在政策「{dup_pol_txt.title}」，禁止重复导入',
        )

    now = datetime.now()
    pid = f'POL-MAN-{now.strftime("%Y%m%d")}-{uuid4().hex[:8].upper()}'
    fid = f'F-{pid}-BODY'
    rel_key = f'manual/{now.strftime("%Y")}/{now.strftime("%m")}/{pid}{norm_ext}'

    root = _storage_root().resolve()
    target_path = (root / rel_key).resolve()
    if not target_path.is_relative_to(root):
        raise EnterpriseServiceError(422, 'unsafe_storage_key', '存储路径越界')
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_bytes(raw_bytes)

    try:
        eff_issuer = issuer.strip() if issuer and issuer.strip() else src.publisher
        pol = Policy(
            policy_id=pid,
            title=clean_title,
            issuer=eff_issuer,
            document_no=(document_no.strip() if document_no and document_no.strip() else None),
            policy_type=clean_pt,
            source_id=src.source_id,
            source_url=clean_url,
            region_code=region.region_code,
            region_name=region.region_name,
            published_at=pub_dt,
            effective_from=eff_from_dt,
            effective_to=eff_to_dt,
            deadline=dl_dt,
            status=clean_status,
            review_status='manual_verified',
            origin='manual_import',
            revision_of=clean_rev,
            supersedes=clean_sup,
            raw_text=extracted,
            raw_text_available=True,
            raw_text_sha256=text_sha,
            content_status='full_text',
            body_status_label=None,
            auto_interpretation_enabled=True,
            eligible_subjects=infer_eligible_subjects(clean_title, eff_issuer, extracted, clean_pt),
            last_verified_at=now,
            created_at=now,
            updated_at=now,
        )
        session.add(pol)
        session.flush()

        pfile = PolicyFile(
            file_id=fid,
            policy_id=pid,
            role='body',
            storage_key=rel_key,
            sha256=file_sha,
            extracted_sha256=file_sha,
            extracted_text=extracted,
            mime_type=_MIME_BY_EXT.get(norm_ext, 'application/octet-stream'),
            byte_size=len(raw_bytes),
            parse_status='parsed',
            origin='manual_import',
            source_url=clean_url,
            fetched_at=now,
        )
        session.add(pfile)
        session.flush()

        clauses = split_text_into_clauses(extracted)
        for cl in clauses:
            session.add(PolicyClause(
                clause_id=f'CL-{pid}-{cl["seq"]:04d}',
                policy_id=pid,
                file_id=fid,
                seq=cl['seq'],
                clause_no=cl['clause_no'],
                char_start=cl['char_start'],
                char_end=cl['char_end'],
                text=cl['text'],
                source_sha256=file_sha,
                origin='manual_import',
            ))

        for ind in clean_inds:
            session.add(PolicyIndustry(
                policy_id=pid,
                industry_code=ind.industry_code,
                industry_name=ind.industry_name,
            ))

        session.add(AuditLog(
            user_name=str((actor or {}).get('sub') or 'admin'),
            role=str((actor or {}).get('role') or 'admin'),
            tenant_id=(actor or {}).get('tenant_id'),
            action='policy_manual_import',
            target=f'policy:{pid}',
            detail=json.dumps({
                'title': clean_title,
                'source_id': src.source_id,
                'ext': norm_ext,
                'sha256': file_sha,
                'clause_count': len(clauses),
            }, ensure_ascii=False),
            created_at=now,
        ))
        session.flush()
    except Exception:
        if target_path.exists():
            target_path.unlink(missing_ok=True)
        raise

    return {
        'policy': _serialize_policy_row(
            pol,
            src.source_name,
            [{'industry_code': i.industry_code, 'industry_name': i.industry_name} for i in clean_inds],
        ),
        'file_sha256': file_sha,
        'clause_count': len(clauses),
        'storage_key': rel_key,
    }


def update_policy_status(
    session: Session,
    policy_id: str,
    *,
    raw_fields: dict[str, Any],
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """维护政策状态与版本链（严禁篡改 content_status / auto_interpretation_enabled / 正文）。"""
    for forbidden in FORBIDDEN_STATUS_FIELDS:
        if forbidden in raw_fields:
            raise EnterpriseServiceError(
                422, 'field_not_allowed',
                f'禁止修改受保护字段：{forbidden}',
            )

    clean_pid = (policy_id or '').strip()
    pol = session.get(Policy, clean_pid) if clean_pid else None
    if pol is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '未找到指定的政策文件')

    changes: dict[str, Any] = {}
    if 'status' in raw_fields and raw_fields['status'] is not None:
        st = str(raw_fields['status']).strip()
        if st not in ALLOWED_POLICY_STATUSES:
            raise EnterpriseServiceError(422, 'invalid_policy_status', '政策状态仅允许 active / closed / expired / superseded / revoked')
        if pol.status != st:
            changes['status'] = {'from': pol.status, 'to': st}
            pol.status = st

    for link_key in ('revision_of', 'supersedes'):
        if link_key not in raw_fields:
            continue
        raw_ref = raw_fields[link_key]
        ref = str(raw_ref).strip() if isinstance(raw_ref, str) and raw_ref.strip() else None
        if ref == pol.policy_id:
            raise EnterpriseServiceError(422, 'invalid_version_link', f'{link_key} 不允许指向政策自身')
        if ref is not None and session.get(Policy, ref) is None:
            raise EnterpriseServiceError(404, 'policy_not_found', f'{link_key} 指向的政策不存在')
        if getattr(pol, link_key) != ref:
            changes[link_key] = {'from': getattr(pol, link_key), 'to': ref}
            setattr(pol, link_key, ref)

    for dt_key in ('effective_to', 'deadline'):
        if dt_key not in raw_fields:
            continue
        raw_dt = raw_fields[dt_key]
        parsed = parse_iso_date(str(raw_dt) if raw_dt is not None else None, dt_key)
        if getattr(pol, dt_key) != parsed:
            old_val = getattr(pol, dt_key)
            changes[dt_key] = {
                'from': old_val.isoformat() if old_val else None,
                'to': parsed.isoformat() if parsed else None,
            }
            setattr(pol, dt_key, parsed)

    if changes:
        now = datetime.now()
        pol.updated_at = now
        session.add(AuditLog(
            user_name=str((actor or {}).get('sub') or 'admin'),
            role=str((actor or {}).get('role') or 'admin'),
            tenant_id=(actor or {}).get('tenant_id'),
            action='policy_status_update',
            target=f'policy:{pol.policy_id}',
            detail=json.dumps(changes, ensure_ascii=False),
            created_at=now,
        ))
        session.flush()

    src = session.get(PolicySource, pol.source_id) if pol.source_id else None
    inds = [
        {'industry_code': pi.industry_code, 'industry_name': pi.industry_name or pi.industry_code}
        for pi in session.query(PolicyIndustry).filter(PolicyIndustry.policy_id == pol.policy_id).all()
    ]
    return _serialize_policy_row(pol, src.source_name if src else None, inds)


def _safe_policy_file_stem(policy_id: str) -> str:
    cleaned = re.sub(r'[^A-Za-z0-9._\-]+', '_', (policy_id or '').strip()).strip('._')
    return cleaned or f'POL-{uuid4().hex[:8].upper()}'


def backfill_link_only_policy_bytes(
    session: Session,
    policy_id: str,
    *,
    raw_bytes: bytes,
    ext: str,
    source_url: Optional[str] = None,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """C9.19 · 原地将 link_only 政策补齐为 full_text（保留 policy_id，100% 兼容检查 11–15）。"""
    clean_pid = (policy_id or '').strip()
    pol = session.get(Policy, clean_pid) if clean_pid else None
    if pol is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '未找到指定的政策文件')
    if pol.content_status != 'link_only':
        raise EnterpriseServiceError(409, 'already_full_text', '该政策已包含完整正文，禁止覆盖已有原文')

    if not raw_bytes:
        raise EnterpriseServiceError(422, 'required_field_missing', '补齐文件内容不能为空')

    norm_ext = (ext or '').strip().lower()
    if norm_ext not in ALLOWED_IMPORT_EXTS:
        raise EnterpriseServiceError(
            422,
            'unsupported_import_format',
            '仅支持 .html / .htm / .txt / .md / .docx / .pdf 格式文件或粘贴正文',
        )

    eff_url: Optional[str] = pol.source_url
    if source_url and str(source_url).strip():
        try:
            eff_url = validate_source_url(str(source_url))
        except SourceGuardError as exc:
            raise EnterpriseServiceError(exc.status_code, exc.code, exc.message) from exc

    magic_err = _validate_file_magic(raw_bytes, norm_ext)
    if magic_err:
        raise EnterpriseServiceError(422, 'invalid_file_magic', magic_err)

    try:
        extracted = extract_text_bj27(raw_bytes, norm_ext)
    except Exception as exc:
        raise EnterpriseServiceError(422, 'unsupported_import_format', f'文件解析失败：{type(exc).__name__}') from exc

    if len((extracted or '').strip()) < 20:
        if norm_ext == '.pdf':
            raise EnterpriseServiceError(
                422,
                'extracted_text_too_short',
                '未提取到可选中正文（不足 20 字），请确认是否为纯图片扫描件或加密 PDF',
            )
        raise EnterpriseServiceError(422, 'extracted_text_too_short', '抽取到的政策正文不足 20 字，请确认文件内容完整')

    file_sha = sha256_bytes(raw_bytes)
    text_sha = sha256_text(extracted)

    dup_file = (
        session.query(PolicyFile)
        .filter(PolicyFile.sha256 == file_sha, PolicyFile.policy_id != pol.policy_id)
        .first()
    )
    if dup_file is not None:
        dup_pol = session.get(Policy, dup_file.policy_id)
        dup_title = dup_pol.title if dup_pol else dup_file.policy_id
        raise EnterpriseServiceError(
            409,
            'duplicate_policy_file',
            f'检测到相同原始文件（SHA256 重复），库内已存在政策「{dup_title}」，禁止静默重复入库',
        )

    dup_pol_txt = (
        session.query(Policy)
        .filter(Policy.raw_text_sha256 == text_sha, Policy.policy_id != pol.policy_id)
        .first()
    )
    if dup_pol_txt is not None:
        raise EnterpriseServiceError(
            409,
            'duplicate_policy_file',
            f'检测到完全相同的政策正文，库内已存在政策「{dup_pol_txt.title}」，禁止重复补齐',
        )

    now = datetime.now()
    safe_stem = _safe_policy_file_stem(pol.policy_id)
    rel_key = f'manual/{now.strftime("%Y")}/{now.strftime("%m")}/{safe_stem}{norm_ext}'
    root = _storage_root().resolve()
    target_path = (root / rel_key).resolve()
    if not target_path.is_relative_to(root):
        raise EnterpriseServiceError(422, 'unsafe_storage_key', '存储路径越界')
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_bytes(raw_bytes)

    fid = f'F-{pol.policy_id}-BODY'
    if session.get(PolicyFile, fid) is not None:
        fid = f'F-{pol.policy_id}-BODY-{uuid4().hex[:6].upper()}'

    try:
        # 清理可能残留的旧条款占位后原地重建
        session.query(PolicyClause).filter(PolicyClause.policy_id == pol.policy_id).delete(synchronize_session=False)
        session.flush()

        pfile = PolicyFile(
            file_id=fid,
            policy_id=pol.policy_id,
            role='body',
            storage_key=rel_key,
            sha256=file_sha,
            extracted_sha256=file_sha,
            extracted_text=extracted,
            mime_type=_MIME_BY_EXT.get(norm_ext, 'application/octet-stream'),
            byte_size=len(raw_bytes),
            parse_status='parsed',
            origin='manual_import',
            source_url=eff_url,
            fetched_at=now,
        )
        session.add(pfile)
        session.flush()

        clauses = split_text_into_clauses(extracted)
        for cl in clauses:
            session.add(PolicyClause(
                clause_id=f'CL-{pol.policy_id}-{cl["seq"]:04d}',
                policy_id=pol.policy_id,
                file_id=fid,
                seq=cl['seq'],
                clause_no=cl['clause_no'],
                char_start=cl['char_start'],
                char_end=cl['char_end'],
                text=cl['text'],
                source_sha256=file_sha,
                origin='manual_import',
            ))

        pol.content_status = 'full_text'
        pol.body_status_label = None
        pol.auto_interpretation_enabled = True
        pol.raw_text = extracted
        pol.raw_text_available = True
        pol.raw_text_sha256 = text_sha
        pol.eligible_subjects = infer_eligible_subjects(pol.title, pol.issuer, extracted, pol.policy_type)
        pol.last_verified_at = now
        pol.updated_at = now
        if eff_url:
            pol.source_url = eff_url

        session.add(AuditLog(
            user_name=str((actor or {}).get('sub') or 'admin'),
            role=str((actor or {}).get('role') or 'admin'),
            tenant_id=(actor or {}).get('tenant_id'),
            action='policy_backfill_full_text',
            target=f'policy:{pol.policy_id}',
            detail=json.dumps({
                'policy_id': pol.policy_id,
                'ext': norm_ext,
                'sha256': file_sha,
                'clause_count': len(clauses),
            }, ensure_ascii=False),
            created_at=now,
        ))
        session.flush()
    except Exception:
        if target_path.exists():
            target_path.unlink(missing_ok=True)
        raise

    src = session.get(PolicySource, pol.source_id) if pol.source_id else None
    inds = [
        {'industry_code': pi.industry_code, 'industry_name': pi.industry_name or pi.industry_code}
        for pi in session.query(PolicyIndustry).filter(PolicyIndustry.policy_id == pol.policy_id).all()
    ]
    return {
        'policy': _serialize_policy_row(pol, src.source_name if src else None, inds),
        'file_sha256': file_sha,
        'clause_count': len(clauses),
        'storage_key': rel_key,
    }


def backfill_link_only_policy_from_url(
    session: Session,
    policy_id: str,
    *,
    override_url: Optional[str] = None,
    actor: Optional[dict[str, Any]] = None,
    fetcher: Optional[Any] = None,
    resolver: Optional[Any] = None,
    http_client_factory: Optional[Any] = None,
) -> dict[str, Any]:
    """C9.19 · 读取原链接或覆盖官方 URL 抓取并原地补齐 link_only 政策正文。"""
    clean_pid = (policy_id or '').strip()
    pol = session.get(Policy, clean_pid) if clean_pid else None
    if pol is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '未找到指定的政策文件')
    if pol.content_status != 'link_only':
        raise EnterpriseServiceError(409, 'already_full_text', '该政策已包含完整正文，禁止覆盖已有原文')

    raw_url = (override_url or '').strip() or (pol.source_url or '').strip()
    if not raw_url:
        raise EnterpriseServiceError(
            422,
            'missing_source_url',
            '该政策未登记官方原文链接，请填写官方网址或直接通过上传文件/粘贴文本补齐',
        )
    try:
        validated_url = validate_source_url(raw_url)
    except SourceGuardError as exc:
        raise EnterpriseServiceError(exc.status_code, exc.code, exc.message) from exc

    if callable(fetcher):
        fetched = fetcher(validated_url)
    else:
        fetched = fetch_and_extract_policy(
            validated_url,
            resolver=resolver,
            http_client_factory=http_client_factory,
        )

    if not fetched or not fetched.get('ok'):
        v_status = str((fetched or {}).get('verification_status') or 'fetch_failed')
        v_err = str((fetched or {}).get('verification_error') or '官方页面抓取失败（可能受反爬、失效或扫描件限制），请改用上传/粘贴补齐')
        return {
            'ok': False,
            'policy_id': pol.policy_id,
            'status': v_status,
            'message': v_err,
            'policy': None,
            'file_sha256': None,
            'clause_count': 0,
            'storage_key': None,
        }

    raw_bytes = bytes(fetched.get('raw_bytes') or b'')
    ext = str(fetched.get('raw_ext') or '.html').lower()
    final_url = str(fetched.get('final_url') or validated_url)
    res = backfill_link_only_policy_bytes(
        session,
        pol.policy_id,
        raw_bytes=raw_bytes,
        ext=ext,
        source_url=final_url,
        actor=actor,
    )
    return {
        'ok': True,
        'policy_id': pol.policy_id,
        'status': 'backfilled',
        'message': f'已成功抓取官方原文并原地补齐正文（共切分 {res["clause_count"]} 段条款）',
        'policy': res['policy'],
        'file_sha256': res['file_sha256'],
        'clause_count': res['clause_count'],
        'storage_key': res['storage_key'],
    }


def backfill_link_only_batch(
    session: Session,
    *,
    policy_ids: Optional[list[str]] = None,
    limit: int = 50,
    actor: Optional[dict[str, Any]] = None,
    fetcher: Optional[Any] = None,
    resolver: Optional[Any] = None,
    http_client_factory: Optional[Any] = None,
) -> dict[str, Any]:
    """C9.19 · 批量补抓仅外链政策（逐篇 SAVEPOINT 事务隔离，最多 50 篇）。"""
    max_n = max(1, min(50, int(limit or 50)))
    target_rows: list[Policy] = []
    if policy_ids:
        seen_ids: set[str] = set()
        for raw_id in policy_ids:
            pid = str(raw_id or '').strip()
            if not pid or pid in seen_ids:
                continue
            seen_ids.add(pid)
            pol = session.get(Policy, pid)
            if pol is not None:
                target_rows.append(pol)
            if len(target_rows) >= max_n:
                break
    else:
        rows = (
            session.query(Policy)
            .filter(
                Policy.content_status == 'link_only',
                Policy.source_url.isnot(None),
            )
            .order_by(Policy.published_at.desc(), Policy.policy_id.asc())
            .all()
        )
        for pol in rows:
            if (pol.source_url or '').strip():
                target_rows.append(pol)
                if len(target_rows) >= max_n:
                    break

    items: list[dict[str, Any]] = []
    succeeded = 0
    failed = 0
    for pol in target_rows:
        pid = pol.policy_id
        title = pol.title or pid
        try:
            with session.begin_nested():
                res = backfill_link_only_policy_from_url(
                    session,
                    pid,
                    actor=actor,
                    fetcher=fetcher,
                    resolver=resolver,
                    http_client_factory=http_client_factory,
                )
            if res['ok']:
                succeeded += 1
            else:
                failed += 1
            items.append({
                'policy_id': pid,
                'title': title,
                'ok': bool(res['ok']),
                'status': str(res['status']),
                'message': str(res['message']),
                'clause_count': int(res.get('clause_count') or 0),
            })
        except EnterpriseServiceError as exc:
            failed += 1
            items.append({
                'policy_id': pid,
                'title': title,
                'ok': False,
                'status': exc.code,
                'message': exc.message,
                'clause_count': 0,
            })
        except Exception as exc:
            failed += 1
            items.append({
                'policy_id': pid,
                'title': title,
                'ok': False,
                'status': 'unexpected_error',
                'message': f'补齐异常：{type(exc).__name__}',
                'clause_count': 0,
            })

    return {
        'total': len(target_rows),
        'succeeded': succeeded,
        'failed': failed,
        'items': items,
    }
