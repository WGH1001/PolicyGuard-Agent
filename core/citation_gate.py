# -*- coding: utf-8 -*-
"""C5 · 逐字引用闸门（18 项顺序硬校验、源文件回读 SHA 核验、事实 token 核查与复核入队）。

铁律：
1. 只认逐字原文切片（extracted_text[char_start:char_end] == quote），严禁 difflib/相似度放行；
2. 源文件定位严格限制在允许根目录内（防路径穿越），文件缺失、SHA 不一致或重抽文本不一致一律 fail-closed 判 source_changed；
3. 事实 token 的 semantic_verified 永远为 False（机器不做语义裁决）；
4. 本模块只做校验与复核任务入队/更新，不提交事务，不调模型，禁止标准输出打印。
"""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
from typing import Any, Optional
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import (
    Enterprise,
    EnterpriseProfile,
    Policy,
    PolicyClause,
    PolicyFile,
    PolicyReviewTask,
)
from core.text_normalize import (
    FACT_TOKENS,
    extract_text_bj27,
    extract_text_legacy,
    sha256_bytes,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

INTERPRETATION_SECTIONS: tuple[str, ...] = (
    '一句话结论',
    '谁可能受影响',
    '关键条件与时间',
    '下一步建议',
    '原文出处',
)
REVIEW_TYPE_CITATION_FAILED = 'citation_validation_failed'
REVIEW_TYPE_USER_FEEDBACK = 'user_feedback'

SOFT_ERROR_CODES: frozenset[str] = frozenset({'fact_semantics_uncertain'})

ERROR_LABELS_ZH: dict[str, str] = {
    'invalid_payload': '提交内容格式不合法',
    'policy_not_found': '对应政策不存在',
    'profile_not_found': '企业画像不存在或无权访问',
    'section_missing': '五段式结构缺少必填段落',
    'section_duplicate': '五段式结构存在重复段落',
    'invalid_section': '存在未授权的段落名称',
    'invalid_content': '段落正文不能为空',
    'citations_empty': '段落缺少原文引用依据',
    'invalid_citation': '引用项缺少必需字段或格式异常',
    'clause_not_found': '引用的原文条款不存在',
    'cross_policy_clause': '引用的条款不属于当前政策',
    'source_changed': '源文件缺失、校验值变化或重抽文本不一致',
    'invalid_range': '引用字符起止位置越界或非整数',
    'outside_clause': '引用字符范围超出所属条款边界',
    'quote_mismatch': '引用文字与原文切片不逐字一致',
    'status_marker_missing': '非现行政策缺少状态警示标记',
    'fact_not_found': '数字、日期或文号未在引文或元数据中找到',
    'fact_semantics_uncertain': '事实出现在非逐字解释句中，需人工复核语义',
}


class SourceVerificationError(RuntimeError):
    """源文件缺失、越界或 SHA 校验失败。"""


def has_hard_errors(errors: Optional[list[dict[str, Any]]]) -> bool:
    """仅空数组或全为 fact_semantics_uncertain 时返回 False；其余一律视为硬错误。"""
    if not errors:
        return False
    return any(str((err or {}).get('code') or '') not in SOFT_ERROR_CODES for err in errors)


def _default_source_roots() -> list[tuple[str, Path]]:
    """按优先级返回允许的只读源文件根目录：(profile_kind, path)。"""
    data_root_env = (os.environ.get('PI_DATA_ROOT') or '').strip()
    data_root = Path(data_root_env) if data_root_env else (REPO_ROOT / 'data')
    storage_root_env = (os.environ.get('PI_STORAGE_ROOT') or '').strip()
    storage_root = Path(storage_root_env) if storage_root_env else (data_root / 'storage')
    return [
        ('storage', storage_root),
        ('bj27', data_root / 'migration' / 'beijing_2027_batch' / 'raw_files'),
        ('legacy', data_root / 'migration' / 'pi_export_20261211' / 'files'),
    ]


def _validate_storage_key(storage_key: str) -> PurePosixPath:
    if not storage_key or not isinstance(storage_key, str):
        raise SourceVerificationError('invalid_storage_key')
    if '\\' in storage_key or '\x00' in storage_key or ':' in storage_key:
        raise SourceVerificationError('unsafe_storage_key')
    rel = PurePosixPath(storage_key)
    if rel.is_absolute() or '..' in rel.parts or not rel.parts:
        raise SourceVerificationError('unsafe_storage_key')
    return rel


def resolve_verified_source_path(
    storage_key: str,
    *,
    roots: Optional[list[tuple[str, Path]]] = None,
) -> tuple[Path, str]:
    """在允许根目录内按顺序定位只读源文件，强制防路径穿越。"""
    rel = _validate_storage_key(storage_key)
    rel_parts = rel.parts
    search_roots = roots if roots is not None else _default_source_roots()
    for kind, root in search_roots:
        if not root.is_dir():
            continue
        root_resolved = root.resolve()
        candidate = (root_resolved.joinpath(*rel_parts)).resolve()
        try:
            candidate.relative_to(root_resolved)
        except ValueError as exc:
            raise SourceVerificationError('path_traversal_blocked') from exc
        if candidate.is_file():
            return candidate, kind
    raise SourceVerificationError('source_file_missing')


def read_verified(
    storage_key: str,
    expected_sha256: str,
    *,
    roots: Optional[list[tuple[str, Path]]] = None,
) -> tuple[bytes, str, str]:
    """只读回源校验字节 SHA256，返回 (bytes, root_kind, ext)。"""
    if not expected_sha256 or not isinstance(expected_sha256, str):
        raise SourceVerificationError('missing_expected_sha256')
    path, kind = resolve_verified_source_path(storage_key, roots=roots)
    raw = path.read_bytes()
    actual = sha256_bytes(raw)
    if actual != expected_sha256:
        raise SourceVerificationError('sha256_mismatch')
    return raw, kind, path.suffix.lower()


def _reextract_matches_file(
    raw_bytes: bytes,
    root_kind: str,
    ext: str,
    file_row: PolicyFile,
) -> bool:
    """按文件来源对应的确定性抽取口径重抽，严格要求逐字等于 file.extracted_text。"""
    expected = file_row.extracted_text or ''
    if root_kind == 'bj27':
        extractor = extract_text_bj27
    elif root_kind == 'legacy':
        extractor = extract_text_legacy
    else:
        origin = (file_row.origin or '').strip().lower()
        extractor = extract_text_bj27 if origin in ('online', 'offline', 'beijing_2027_batch', 'manual_import') else extract_text_legacy
    try:
        re_extracted = extractor(raw_bytes, ext)
    except Exception:
        return False
    return re_extracted == expected


def _is_strict_int(val: Any) -> bool:
    return type(val) is int


def _active_policy_status(status: Optional[str]) -> str:
    return (status or '').strip()


def _build_policy_metadata(policies: list[Policy]) -> tuple[dict[str, list[str]], set[str]]:
    """汇总一组政策的精确元数据字段值（用于事实 token 核验）。"""
    meta_by_label: dict[str, list[str]] = {}
    exact_lines: set[str] = set()
    for pol in policies:
        if pol is None:
            continue
        pairs = {
            '发布日期': pol.published_at,
            '生效日期': pol.effective_from,
            '失效日期': pol.effective_to,
            '截止日期': pol.deadline,
            '文号': pol.document_no,
        }
        for label, value in pairs.items():
            if value is not None and str(value).strip():
                val_str = str(value).strip()
                meta_by_label.setdefault(label, [])
                if val_str not in meta_by_label[label]:
                    meta_by_label[label].append(val_str)
                exact_lines.add(f'{label}：{val_str}')
    return meta_by_label, exact_lines


def _validate_single_citation(
    session: Session,
    citation: Any,
    *,
    section_label: Any,
    citation_index: int,
    expected_policy: Optional[Policy],
    allow_multi_policy: bool,
    allowed_policy_ids: Optional[set[str]] = None,
    source_cache: dict[str, bool],
    fail_fn,
) -> Optional[dict[str, Any]]:
    """共享单条引用硬校验（检查 7–15），供五段解读与政策问答共同复用。"""
    # 7. citation 形状合法（含 clause_id、char_start、char_end、quote）
    if (
        not isinstance(citation, dict)
        or not isinstance(citation.get('clause_id'), str)
        or not citation['clause_id'].strip()
        or 'char_start' not in citation
        or 'char_end' not in citation
        or 'quote' not in citation
    ):
        fail_fn('invalid_citation', section=section_label, citation_index=citation_index)
        return None

    # 8. 条款存在
    clause = session.get(PolicyClause, citation['clause_id'])
    if clause is None:
        fail_fn('clause_not_found', section=section_label, citation_index=citation_index)
        return None

    # 9. 条款归属政策检查
    target_policy: Optional[Policy] = expected_policy
    if allowed_policy_ids is not None:
        if clause.policy_id not in allowed_policy_ids:
            fail_fn('cross_policy_clause', section=section_label, citation_index=citation_index)
            return None
        target_policy = session.get(Policy, clause.policy_id)
        if target_policy is None:
            fail_fn('policy_not_found', section=section_label, citation_index=citation_index)
            return None
        if target_policy.content_status != 'full_text' or not target_policy.auto_interpretation_enabled:
            fail_fn('source_changed', section=section_label, citation_index=citation_index)
            return None
    elif allow_multi_policy:
        target_policy = session.get(Policy, clause.policy_id)
        if target_policy is None:
            fail_fn('policy_not_found', section=section_label, citation_index=citation_index)
            return None
        if target_policy.content_status != 'full_text' or not target_policy.auto_interpretation_enabled:
            fail_fn('source_changed', section=section_label, citation_index=citation_index)
            return None
    elif expected_policy is None or clause.policy_id != expected_policy.policy_id:
        fail_fn('cross_policy_clause', section=section_label, citation_index=citation_index)
        return None

    # 10. 文件存在、属于本政策、SHA 与 parse_status 完整
    file_row = session.get(PolicyFile, clause.file_id)
    if (
        file_row is None
        or file_row.policy_id != target_policy.policy_id
        or not file_row.sha256
        or file_row.sha256 != clause.source_sha256
        or file_row.extracted_sha256 != file_row.sha256
        or file_row.parse_status != 'parsed'
        or not (file_row.extracted_text or '')
        or not (file_row.storage_key or '')
    ):
        fail_fn('source_changed', section=section_label, citation_index=citation_index)
        return None

    # 11. 源文件只读回读 + 字节 SHA + 重抽文本逐字一致
    if file_row.file_id not in source_cache:
        try:
            raw_bytes, root_kind, ext = read_verified(file_row.storage_key, file_row.sha256)
            source_cache[file_row.file_id] = _reextract_matches_file(
                raw_bytes, root_kind, ext, file_row,
            )
        except SourceVerificationError:
            source_cache[file_row.file_id] = False
    if not source_cache[file_row.file_id]:
        fail_fn('source_changed', section=section_label, citation_index=citation_index)
        return None

    extracted = file_row.extracted_text or ''
    start = citation.get('char_start')
    end = citation.get('char_end')
    quote = citation.get('quote')

    # 12. char_start/char_end 为整数且 0 <= start < end <= len(extracted_text)
    if (
        not _is_strict_int(start)
        or not _is_strict_int(end)
        or not (0 <= start < end <= len(extracted))
    ):
        fail_fn('invalid_range', section=section_label, citation_index=citation_index)
        return None

    # 13. 引用范围在条款内
    if not (clause.char_start <= start < end <= clause.char_end):
        fail_fn('outside_clause', section=section_label, citation_index=citation_index)
        return None

    # 14. 逐字切片一致（严禁模糊相似度放行）
    if not isinstance(quote, str) or extracted[start:end] != quote:
        fail_fn('quote_mismatch', section=section_label, citation_index=citation_index)
        return None

    # 15. 条款自身切片与源文件一致
    if extracted[clause.char_start:clause.char_end] != clause.text:
        fail_fn('source_changed', section=section_label, citation_index=citation_index)
        return None

    pol_status = _active_policy_status(target_policy.status) or 'active'
    return {
        'section': str(section_label),
        'citation_index': citation_index,
        'policy_id': target_policy.policy_id,
        'clause_id': clause.clause_id,
        'clause_seq': int(clause.seq),
        'title': target_policy.title,
        'clause_no': clause.clause_no or f'段{clause.seq}',
        'path': clause.path,
        'file_id': file_row.file_id,
        'role': file_row.role,
        'member_path': clause.member_path,
        'page_no': clause.page_no,
        'source_url': file_row.source_url or target_policy.source_url,
        'policy_status': pol_status,
        'quote': quote,
        'char_start': start,
        'char_end': end,
        'clause_char_start': int(clause.char_start),
        'clause_char_end': int(clause.char_end),
        'status_marker': f'[状态:{pol_status}]',
        '_policy_obj': target_policy,
    }


def _validate_fact_tokens(
    content: str,
    *,
    section_label: Any,
    quotes: list[str],
    quote_positions: list[int],
    policies: list[Policy],
    has_citations: bool,
    facts_out: list[dict[str, Any]],
    fail_fn,
) -> None:
    """共享事实 token 核验（检查 17 & 18），供五段解读与政策问答共同复用。"""
    if not content or not policies:
        return
    meta_by_label, exact_meta_lines = _build_policy_metadata(policies)
    known_doc_nos = [p.document_no for p in policies if p is not None and p.document_no]

    for kind, pattern in FACT_TOKENS.items():
        for match in pattern.finditer(content):
            token = match.group(0)
            if kind == 'document_no':
                known = [m.group(0) for q in quotes for m in pattern.finditer(q)] + known_doc_nos
                candidates = [val for val in known if token.endswith(val)]
                if candidates:
                    token = max(candidates, key=len)
            origins: list[dict[str, Any]] = [
                {'type': 'quote', 'citation_index': quote_positions[i]}
                for i, q in enumerate(quotes)
                if token in q
            ]
            for label, vals in meta_by_label.items():
                if token in vals:
                    origins.append({'type': 'metadata', 'field': label})
            facts_out.append({
                'section': str(section_label),
                'kind': kind,
                'token': token,
                'origins': origins,
                'literal_found': bool(origins),
                'semantic_verified': False,
            })
            if not origins:
                fail_fn(
                    'fact_not_found',
                    section=section_label,
                    citation_index=0 if has_citations else None,
                    kind=kind,
                    token=token,
                )
            elif content not in quotes and content not in exact_meta_lines:
                first_quote_idx = next(
                    (o['citation_index'] for o in origins if o['type'] == 'quote'),
                    0 if has_citations else None,
                )
                fail_fn(
                    'fact_semantics_uncertain',
                    section=section_label,
                    citation_index=first_quote_idx,
                    kind=kind,
                    token=token,
                )


def validate_citations(
    session: Session,
    tenant_id: int,
    payload: Any,
    *,
    enqueue_review: bool = True,
    interpretation_id: Optional[int] = None,
    enterprise_id: Optional[int] = None,
) -> dict[str, Any]:
    """顺序执行 18 项引用闸门校验。不提交事务，返回结构化校验结果。"""
    errors: list[dict[str, Any]] = []
    derived: list[dict[str, Any]] = []
    facts: list[dict[str, Any]] = []
    source_cache: dict[str, bool] = {}

    def fail(code: str, section: Any = None, citation_index: Optional[int] = None, **details: Any) -> None:
        item: dict[str, Any] = {
            'code': code,
            'message': ERROR_LABELS_ZH.get(code, code),
            'section': section,
            'citation_index': citation_index,
        }
        item.update(details)
        errors.append(item)

    # 1. payload 必须为对象
    if not isinstance(payload, dict):
        payload = {}
        fail('invalid_payload')

    pid = payload.get('policy_id')
    policy: Optional[Policy] = None
    # 2. 政策存在；PG 加行锁 FOR UPDATE
    if isinstance(pid, str) and pid.strip():
        stmt = select(Policy).where(Policy.policy_id == pid)
        dialect_name = getattr(getattr(session, 'bind', None), 'dialect', None)
        if dialect_name is not None and dialect_name.name == 'postgresql':
            stmt = stmt.with_for_update()
        policy = session.scalar(stmt)
    if policy is None:
        fail('policy_not_found')

    # 3. 画像存在、属于当前租户且对应企业未归档
    raw_profile_id = payload.get('profile_id')
    profile_obj: Optional[EnterpriseProfile] = None
    resolved_ent_id = enterprise_id
    if _is_strict_int(raw_profile_id):
        profile_obj = (
            session.query(EnterpriseProfile)
            .filter(
                EnterpriseProfile.id == raw_profile_id,
                EnterpriseProfile.tenant_id == int(tenant_id),
            )
            .first()
        )
        if profile_obj is not None:
            ent = (
                session.query(Enterprise)
                .filter(
                    Enterprise.id == profile_obj.enterprise_id,
                    Enterprise.tenant_id == int(tenant_id),
                    Enterprise.archived_at.is_(None),
                )
                .first()
            )
            if ent is None:
                profile_obj = None
            elif resolved_ent_id is None:
                resolved_ent_id = int(ent.id)
    if profile_obj is None:
        fail('profile_not_found')

    # 4. 五段齐全、不重复、段名合法
    sections = payload.get('sections')
    if not isinstance(sections, list):
        sections = []
    names = [s.get('section') for s in sections if isinstance(s, dict)]
    for name in INTERPRETATION_SECTIONS:
        if name not in names:
            fail('section_missing', section=name)
        elif names.count(name) > 1:
            fail('section_duplicate', section=name)

    policy_status = _active_policy_status(policy.status) if policy is not None else ''
    is_non_active = bool(policy is not None and policy_status not in ('', 'active'))
    status_marker = f'[状态:{policy_status}]' if policy_status else ''

    for position, section in enumerate(sections):
        if not isinstance(section, dict):
            fail('invalid_section', section=position)
            continue
        name = section.get('section')
        if name not in INTERPRETATION_SECTIONS:
            fail('invalid_section', section=position)
        # 5. 每段 content 非空
        content = section.get('content')
        if not isinstance(content, str) or not content.strip():
            fail('invalid_content', section=name)
            content = ''
        # 6. 每段 citations 非空
        citations = section.get('citations')
        if not isinstance(citations, list) or not citations:
            fail('citations_empty', section=name)
            citations = []

        quotes: list[str] = []
        quote_positions: list[int] = []

        for index, citation in enumerate(citations):
            validated = _validate_single_citation(
                session,
                citation,
                section_label=name,
                citation_index=index,
                expected_policy=policy,
                allow_multi_policy=False,
                source_cache=source_cache,
                fail_fn=fail,
            )
            if validated is None:
                continue
            validated.pop('_policy_obj', None)
            quotes.append(validated['quote'])
            quote_positions.append(index)
            derived.append(validated)

        # 16. 非现行政策必须包含 [状态:<status>]
        if is_non_active and status_marker not in content:
            fail('status_marker_missing', section=name, expected_marker=status_marker)

        # 17 & 18. 事实 token（日期/金额/文号）核验
        if policy is not None and content:
            _validate_fact_tokens(
                content,
                section_label=name,
                quotes=quotes,
                quote_positions=quote_positions,
                policies=[policy],
                has_citations=bool(citations),
                facts_out=facts,
                fail_fn=fail,
            )

    has_hard = has_hard_errors(errors)
    review_code: Optional[str] = None
    if has_hard and policy is not None and enqueue_review:
        stmt_rev = (
            select(PolicyReviewTask)
            .where(
                PolicyReviewTask.policy_id == policy.policy_id,
                PolicyReviewTask.review_type == REVIEW_TYPE_CITATION_FAILED,
                PolicyReviewTask.status == 'pending',
            )
            .order_by(PolicyReviewTask.id.asc())
        )
        dialect_name = getattr(getattr(session, 'bind', None), 'dialect', None)
        if dialect_name is not None and dialect_name.name == 'postgresql':
            stmt_rev = stmt_rev.with_for_update()
        review = session.scalar(stmt_rev)
        if review is None:
            review = PolicyReviewTask(
                review_code='REV-CITE-' + uuid4().hex,
                policy_id=policy.policy_id,
                review_type=REVIEW_TYPE_CITATION_FAILED,
                risk_level='high',
                status='pending',
                interpretation_id=interpretation_id,
                tenant_id=int(tenant_id),
                enterprise_id=resolved_ent_id,
                history=[],
            )
            session.add(review)
        else:
            if interpretation_id is not None:
                review.interpretation_id = interpretation_id
            if resolved_ent_id is not None:
                review.enterprise_id = resolved_ent_id
            review.tenant_id = int(tenant_id)
        review.reason = json.dumps(errors, ensure_ascii=False)
        review.summary = payload if isinstance(payload, dict) else {}
        session.flush()
        review_code = review.review_code

    return {
        'publishable': not has_hard,
        'review_status': 'needs_human_review' if has_hard else 'auto_checked',
        'policy_id': pid if isinstance(pid, str) else None,
        'profile_id': raw_profile_id if _is_strict_int(raw_profile_id) else None,
        'errors': errors,
        'citations': derived,
        'facts': facts,
        'review_code': review_code,
    }


def validate_qa_citations(
    session: Session,
    tenant_id: int,
    payload: Any,
) -> dict[str, Any]:
    """C6 · 政策问答引用校验（共用检查 7–18，严控整条转拒答口径）。

    规则：
    - 仅当 citations 非空、无任何硬错误且无 fact_not_found 时 accepted=True；
    - 仅剩 fact_semantics_uncertain 时保留逐字引文，semantic_verified 恒为 False；
    - 若 payload 指定 allowed_policy_ids 白名单，仅放行集合内关联 full_text 政策，
      集合外跨政策引用仍判 cross_policy_clause，且非现行政策仍强检 [状态:<status>]。
    """
    _ = int(tenant_id)  # 强制要求显式传入租户上下文
    errors: list[dict[str, Any]] = []
    derived: list[dict[str, Any]] = []
    facts: list[dict[str, Any]] = []
    source_cache: dict[str, bool] = {}

    def fail(code: str, section: Any = None, citation_index: Optional[int] = None, **details: Any) -> None:
        item: dict[str, Any] = {
            'code': code,
            'message': ERROR_LABELS_ZH.get(code, code),
            'section': section,
            'citation_index': citation_index,
        }
        item.update(details)
        errors.append(item)

    if not isinstance(payload, dict):
        fail('invalid_payload', section='问答回复')
        return {
            'accepted': False,
            'errors': errors,
            'hard_errors': errors,
            'citations': [],
            'facts': [],
            'has_uncertain_semantics': False,
        }

    answer = payload.get('answer')
    if not isinstance(answer, str) or not answer.strip():
        fail('invalid_content', section='问答回复')
        answer = ''

    citations = payload.get('citations')
    if not isinstance(citations, list) or not citations:
        fail('citations_empty', section='问答回复')
        citations = []

    raw_pid = payload.get('policy_id')
    expected_policy: Optional[Policy] = None
    allow_multi = not (isinstance(raw_pid, str) and raw_pid.strip())
    if not allow_multi:
        expected_policy = session.get(Policy, raw_pid.strip())
        if expected_policy is None:
            fail('policy_not_found', section='问答回复')

    raw_allowed = payload.get('allowed_policy_ids')
    allowed_policy_ids: Optional[set[str]] = None
    if isinstance(raw_allowed, (list, tuple, set, frozenset)):
        allowed_policy_ids = {p.strip() for p in raw_allowed if isinstance(p, str) and p.strip()}
        if expected_policy is not None:
            allowed_policy_ids.add(expected_policy.policy_id)

    quotes: list[str] = []
    quote_positions: list[int] = []
    cited_policies_by_id: dict[str, Policy] = {}
    if expected_policy is not None:
        cited_policies_by_id[expected_policy.policy_id] = expected_policy

    for index, citation in enumerate(citations):
        validated = _validate_single_citation(
            session,
            citation,
            section_label='问答回复',
            citation_index=index,
            expected_policy=expected_policy,
            allow_multi_policy=allow_multi,
            allowed_policy_ids=allowed_policy_ids,
            source_cache=source_cache,
            fail_fn=fail,
        )
        if validated is None:
            continue
        pol_obj = validated.pop('_policy_obj', None)
        if pol_obj is not None:
            cited_policies_by_id[pol_obj.policy_id] = pol_obj
        quotes.append(validated['quote'])
        quote_positions.append(index)
        derived.append(validated)

    # 16. 被引用或指定的任一非现行政策必须包含 [状态:<status>]
    checked_markers: set[str] = set()
    for pol in cited_policies_by_id.values():
        pol_status = _active_policy_status(pol.status)
        if pol_status and pol_status != 'active' and pol_status not in checked_markers:
            checked_markers.add(pol_status)
            marker = f'[状态:{pol_status}]'
            if marker not in answer:
                fail('status_marker_missing', section='问答回复', expected_marker=marker)

    # 17 & 18. 事实 token 核验
    if answer and cited_policies_by_id:
        _validate_fact_tokens(
            answer,
            section_label='问答回复',
            quotes=quotes,
            quote_positions=quote_positions,
            policies=list(cited_policies_by_id.values()),
            has_citations=bool(citations),
            facts_out=facts,
            fail_fn=fail,
        )

    hard_errs = [e for e in errors if str(e.get('code') or '') not in SOFT_ERROR_CODES]
    has_uncertain = any(str(e.get('code') or '') in SOFT_ERROR_CODES for e in errors)
    accepted = len(hard_errs) == 0
    return {
        'accepted': accepted,
        'errors': errors,
        'hard_errors': hard_errs,
        'citations': derived if accepted else [],
        'facts': facts,
        'has_uncertain_semantics': has_uncertain,
    }
