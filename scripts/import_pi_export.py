# -*- coding: utf-8 -*-
"""pi_export_20261211 → PolicyGuard 全局政策库幂等导入。

用法：
    python scripts/import_pi_export.py --verify-only
    python scripts/import_pi_export.py
    python scripts/import_pi_export.py --database-url postgresql+psycopg2://...

规则：
1. 导入前强制校验 manifest 文件 SHA、政策 raw_text SHA、文件 sha256/extracted_sha256、
   条款坐标切片、条件 quote SHA 与切片；任一失败即中止；
2. 全局政策库按 package 内 policy_id 做“政策 upsert + 子表替换”，重复执行结果一致；
3. 36 篇无正文政策固定为 content_status=link_only、
   body_status_label=正文待补充（仅外链）、auto_interpretation_enabled=False；
4. 导入不写 tenant 业务数据，不修改租户隔离表。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import delete, insert
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import models as m  # noqa: E402
from backend.database import create_schema, get_engine, get_session_factory  # noqa: E402

DEFAULT_PACKAGE = ROOT / 'data' / 'migration' / 'pi_export_20261211'
LINK_ONLY_LABEL = '正文待补充（仅外链）'


class PiPackageError(RuntimeError):
    """数据包校验失败。"""


@dataclass
class PiPackage:
    root: Path
    manifest: dict[str, Any]
    verify: dict[str, Any]
    policies: list[dict[str, Any]]
    files: list[dict[str, Any]]
    clauses: list[dict[str, Any]]
    conditions: list[dict[str, Any]]
    sources: list[dict[str, Any]]
    policy_industries: list[dict[str, Any]]
    application_windows: list[dict[str, Any]]
    regions: list[dict[str, Any]]
    industries: list[dict[str, Any]]


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise PiPackageError(f'缺少文件：{path}')
    return json.loads(path.read_text(encoding='utf-8'))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise PiPackageError(f'缺少文件：{path}')
    rows: list[dict[str, Any]] = []
    with path.open('r', encoding='utf-8') as handle:
        for line_no, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise PiPackageError(f'{path.name} 第 {line_no} 行 JSON 非法：{exc}') from exc
    return rows


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        raise PiPackageError(f'缺少文件：{path}')
    with path.open('r', encoding='utf-8-sig', newline='') as handle:
        return list(csv.DictReader(handle))


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _parse_date(raw: Any) -> Optional[date]:
    text = str(raw or '').strip()
    if not text:
        return None
    return date.fromisoformat(text[:10])


def _parse_datetime(raw: Any) -> Optional[datetime]:
    text = str(raw or '').strip()
    if not text:
        return None
    value = datetime.fromisoformat(text.replace('Z', '+00:00'))
    if value.tzinfo is not None:
        value = value.replace(tzinfo=None)
    return value


def _parse_decimal(raw: Any) -> Optional[Decimal]:
    text = str(raw or '').strip()
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise PiPackageError(f'非法数值：{raw!r}') from exc


def _parse_int(raw: Any, default: int = 0) -> int:
    text = str(raw or '').strip()
    return int(text) if text else default


def _parse_bool(raw: Any, default: bool = False) -> bool:
    if isinstance(raw, bool):
        return raw
    text = str(raw or '').strip().lower()
    if not text:
        return default
    return text in ('1', 'true', 'yes', 'on')


def _load_rows(root: Path) -> dict[str, list[dict[str, Any]]]:
    dictionaries = root / 'dictionaries'
    return {
        'policies': _read_jsonl(root / 'policies.jsonl'),
        'files': _read_jsonl(root / 'files.jsonl'),
        'clauses': _read_jsonl(root / 'clauses.jsonl'),
        'conditions': _read_jsonl(root / 'conditions.jsonl'),
        'sources': _read_jsonl(root / 'sources.jsonl'),
        'policy_industries': _read_jsonl(root / 'policy_industries.jsonl'),
        'application_windows': _read_jsonl(root / 'application_windows.jsonl'),
        'regions': _read_csv(dictionaries / 'region_map.csv'),
        'industries': _read_csv(dictionaries / 'industry_map.csv'),
    }


def _unique_problem(name: str, rows: list[dict[str, Any]], key: str) -> list[str]:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for row in rows:
        value = str(row.get(key) or '')
        if value in seen:
            duplicates.add(value)
        seen.add(value)
    if duplicates:
        sample = '、'.join(sorted(duplicates)[:5])
        return [f'{name}.{key} 存在重复：{sample}']
    return []


def _check_package(
    root: Path,
    manifest: dict[str, Any],
    verify: dict[str, Any],
    rows: dict[str, list[dict[str, Any]]],
) -> tuple[dict[str, int], list[str]]:
    problems: list[str] = []
    counts = {
        'policies': len(rows['policies']),
        'policies_with_raw_text': sum(1 for r in rows['policies'] if _parse_bool(r.get('raw_text_available'))),
        'policies_without_raw_text': sum(1 for r in rows['policies'] if not _parse_bool(r.get('raw_text_available'))),
        'files': len(rows['files']),
        'clauses': len(rows['clauses']),
        'conditions': len(rows['conditions']),
        'sources_total': len(rows['sources']),
        'sources_ledger': sum(1 for r in rows['sources'] if r.get('origin') == 'ledger'),
        'sources_corpus': sum(1 for r in rows['sources'] if r.get('origin') == 'corpus'),
        'regions': len(rows['regions']),
        'industries': len(rows['industries']),
        'policy_industries': len(rows['policy_industries']),
        'application_windows': len(rows['application_windows']),
    }

    if not verify.get('ok'):
        problems.append('VERIFY.json.ok 不为 true')

    expected = manifest.get('expected_counts') or {}
    for key, expected_value in expected.items():
        actual = counts.get(key)
        if actual != expected_value:
            problems.append(f'计数不符 {key}: expected={expected_value}, actual={actual}')
    for key in ('policies', 'files', 'clauses', 'conditions', 'regions', 'industries'):
        if counts.get(key) != (manifest.get('counts') or {}).get(key):
            problems.append(f'manifest.counts.{key} 与导出文件行数不一致')

    for name, key in (
        ('policies', 'policy_id'),
        ('files', 'file_id'),
        ('clauses', 'clause_id'),
        ('conditions', 'gold_id'),
        ('sources', 'source_id'),
        ('application_windows', 'window_id'),
    ):
        problems.extend(_unique_problem(name, rows[name], key))

    # 1) manifest 内每个文件的实际 SHA
    manifest_files = manifest.get('files') or {}
    checked_files = 0
    for relative, expected_sha in manifest_files.items():
        target = root / relative
        if not target.is_file():
            problems.append(f'manifest 文件缺失：{relative}')
            continue
        actual_sha = _sha256_bytes(target.read_bytes())
        if actual_sha != expected_sha:
            problems.append(f'manifest 文件 SHA 不符：{relative}')
        checked_files += 1
    if checked_files != len(manifest_files):
        problems.append(f'manifest 文件校验数量不符：{checked_files}/{len(manifest_files)}')

    policy_map = {str(r['policy_id']): r for r in rows['policies']}
    file_map = {str(r['file_id']): r for r in rows['files']}
    region_codes = {str(r.get('region_code') or '') for r in rows['regions']}
    industry_codes = {str(r.get('industry_code') or '') for r in rows['industries']}

    # 2) 政策正文 SHA 与 36 篇仅外链口径
    for policy in rows['policies']:
        policy_id = str(policy['policy_id'])
        available = _parse_bool(policy.get('raw_text_available'))
        raw_text = str(policy.get('raw_text') or '')
        if available:
            if not raw_text.strip():
                problems.append(f'{policy_id} 标记有正文但 raw_text 为空')
            elif _sha256_text(raw_text) != str(policy.get('raw_text_sha256') or ''):
                problems.append(f'{policy_id} raw_text SHA 不符')
        else:
            if raw_text.strip():
                problems.append(f'{policy_id} 标记仅外链但 raw_text 非空')
            if policy.get('raw_text_sha256'):
                problems.append(f'{policy_id} 仅外链但存在 raw_text_sha256')
        region_code = str(policy.get('region_code') or '')
        if region_code and region_code not in region_codes:
            problems.append(f'{policy_id} 地区代码不在字典中：{region_code}')

    # 3) 文件 SHA / extracted_text SHA / 字节数
    for file_row in rows['files']:
        file_id = str(file_row['file_id'])
        storage_key = str(file_row.get('storage_key') or '')
        target = root / 'files' / storage_key
        if not target.is_file():
            problems.append(f'{file_id} 文件不存在：{storage_key}')
            continue
        data = target.read_bytes()
        if _sha256_bytes(data) != str(file_row.get('sha256') or ''):
            problems.append(f'{file_id} 文件 SHA 不符')
        if str(file_row.get('byte_size') or '').strip() and _parse_int(file_row.get('byte_size')) != len(data):
            problems.append(f'{file_id} byte_size 不符')
        # 导出约定：extracted_sha256 记录源文件 SHA（与 sha256 相同）；仅外链文件为空。
        extracted_sha = str(file_row.get('extracted_sha256') or '').strip()
        if extracted_sha and extracted_sha != str(file_row.get('sha256') or ''):
            problems.append(f'{file_id} extracted_sha256 与源文件 SHA 不一致')

    # 4) 条款坐标逐字切片
    for clause in rows['clauses']:
        clause_id = str(clause['clause_id'])
        file_row = file_map.get(str(clause['file_id']))
        if file_row is None:
            problems.append(f'{clause_id} 引用文件不存在')
            continue
        text = str(file_row.get('extracted_text') or '')
        start = _parse_int(clause.get('char_start'))
        end = _parse_int(clause.get('char_end'))
        if start < 0 or end < start or end > len(text):
            problems.append(f'{clause_id} 坐标越界：{start}:{end}/{len(text)}')
        elif text[start:end] != str(clause.get('text') or ''):
            problems.append(f'{clause_id} 坐标切片与条款文本不一致')
        if clause.get('source_sha256') and str(clause.get('source_sha256')) != str(file_row.get('sha256') or ''):
            problems.append(f'{clause_id} source_sha256 与文件 SHA 不一致')

    # 5) 条件 quote SHA 与政策原文切片
    for condition in rows['conditions']:
        gold_id = str(condition['gold_id'])
        quote = str(condition.get('quote') or '')
        if _sha256_text(quote) != str(condition.get('quote_sha256') or ''):
            problems.append(f'{gold_id} quote SHA 不符')
        policy = policy_map.get(str(condition.get('policy_id') or ''))
        if policy is None:
            problems.append(f'{gold_id} 引用政策不存在')
            continue
        raw_text = str(policy.get('raw_text') or '')
        start = _parse_int(condition.get('char_start'))
        end = _parse_int(condition.get('char_end'))
        if start < 0 or end < start or end > len(raw_text):
            problems.append(f'{gold_id} 条件坐标越界：{start}:{end}/{len(raw_text)}')
        elif raw_text[start:end] != quote:
            problems.append(f'{gold_id} 条件坐标切片与 quote 不一致')

    # 6) 行业映射/申报窗口的引用完整性
    for row in rows['policy_industries']:
        if str(row.get('policy_id') or '') not in policy_map:
            problems.append(f"policy_industries 引用政策不存在：{row.get('policy_id')}")
        if str(row.get('industry_code') or '') not in industry_codes:
            problems.append(f"policy_industries 引用行业不存在：{row.get('industry_code')}")
    for row in rows['application_windows']:
        if str(row.get('policy_id') or '') not in policy_map:
            problems.append(f"application_windows 引用政策不存在：{row.get('policy_id')}")

    counts['manifest_files'] = len(manifest_files)
    counts['manifest_files_checked'] = checked_files
    return counts, problems


def _load_and_check(package_dir: Path) -> tuple[PiPackage, dict[str, int], list[str]]:
    root = Path(package_dir)
    manifest = _read_json(root / 'manifest.json')
    verify = _read_json(root / 'VERIFY.json')
    rows = _load_rows(root)
    counts, problems = _check_package(root, manifest, verify, rows)
    package = PiPackage(
        root=root,
        manifest=manifest,
        verify=verify,
        **rows,
    )
    return package, counts, problems


def verify_package(package_dir: Path = DEFAULT_PACKAGE) -> dict[str, Any]:
    """只校验不写库；返回 {'ok', 'counts', 'problems'}。"""
    try:
        _, counts, problems = _load_and_check(Path(package_dir))
    except PiPackageError as exc:
        return {'ok': False, 'counts': {}, 'problems': [str(exc)]}
    return {'ok': not problems, 'counts': counts, 'problems': problems}


def load_package(package_dir: Path = DEFAULT_PACKAGE) -> PiPackage:
    """校验并加载数据包；校验失败抛出 PiPackageError。"""
    package, _counts, problems = _load_and_check(Path(package_dir))
    if problems:
        preview = '\n'.join(f'- {item}' for item in problems[:20])
        raise PiPackageError(f'数据包校验失败（{len(problems)} 项）：\n{preview}')
    return package


def _region_rows(package: PiPackage) -> list[dict[str, Any]]:
    return [{
        'region_code': str(row.get('region_code') or ''),
        'region_name': str(row.get('region_name') or ''),
        'parent_code': str(row.get('parent_code') or '') or None,
        'level': str(row.get('level') or '') or None,
        'aliases': str(row.get('aliases') or '') or None,
    } for row in package.regions]


def _industry_rows(package: PiPackage) -> list[dict[str, Any]]:
    return [{
        'industry_code': str(row.get('industry_code') or ''),
        'industry_name': str(row.get('industry_name') or ''),
        'parent_code': str(row.get('parent_code') or '') or None,
        'aliases': str(row.get('aliases') or '') or None,
        'is_selectable': _parse_bool(row.get('is_selectable'), True),
    } for row in package.industries]


def _source_rows(package: PiPackage) -> list[dict[str, Any]]:
    return [{
        'source_id': str(row.get('source_id') or ''),
        'source_name': str(row.get('source_name') or ''),
        'source_type': str(row.get('source_type') or '') or None,
        'publisher': str(row.get('publisher') or '') or None,
        'source_url': str(row.get('source_url') or '') or None,
        'access_mode': str(row.get('access_mode') or '') or None,
        'level': str(row.get('level') or '') or None,
        'region_scope': str(row.get('region_scope') or '') or None,
        'owner': str(row.get('owner') or '') or None,
        'status': str(row.get('status') or '') or None,
        'update_frequency': str(row.get('update_frequency') or '') or None,
        'last_checked': _parse_date(row.get('last_checked')),
        'notes': str(row.get('notes') or '') or None,
        'origin': str(row.get('origin') or '') or None,
    } for row in package.sources]


def _policy_rows(package: PiPackage) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in package.policies:
        available = _parse_bool(row.get('raw_text_available'))
        raw_text = str(row.get('raw_text') or '')
        out.append({
            'policy_id': str(row.get('policy_id') or ''),
            'title': str(row.get('title') or ''),
            'issuer': str(row.get('issuer') or '') or None,
            'document_no': str(row.get('document_no') or '') or None,
            'policy_type': str(row.get('policy_type') or '') or None,
            'source_id': str(row.get('source_id') or '') or None,
            'source_url': str(row.get('source_url') or '') or None,
            'region_code': str(row.get('region_code') or '') or None,
            'region_name': str(row.get('region_name') or '') or None,
            'published_at': _parse_date(row.get('published_at')),
            'effective_from': _parse_date(row.get('effective_from')),
            'effective_to': _parse_date(row.get('effective_to')),
            'deadline': _parse_date(row.get('deadline')),
            'status': str(row.get('status') or '') or None,
            'review_status': str(row.get('review_status') or '') or None,
            'origin': str(row.get('origin') or '') or None,
            'revision_of': str(row.get('revision_of') or '') or None,
            'supersedes': str(row.get('supersedes') or '') or None,
            'raw_text': raw_text if available else None,
            'raw_text_available': available,
            'raw_text_sha256': str(row.get('raw_text_sha256') or '') if available else None,
            'content_status': 'full_text' if available else 'link_only',
            'body_status_label': None if available else LINK_ONLY_LABEL,
            'auto_interpretation_enabled': available,
            'last_verified_at': _parse_datetime(row.get('last_verified_at')),
        })
    return out


def _file_rows(package: PiPackage) -> list[dict[str, Any]]:
    return [{
        'file_id': str(row.get('file_id') or ''),
        'policy_id': str(row.get('policy_id') or ''),
        'role': str(row.get('role') or '') or None,
        'storage_key': str(row.get('storage_key') or '') or None,
        'sha256': str(row.get('sha256') or '') or None,
        'extracted_sha256': str(row.get('extracted_sha256') or '') or None,
        'extracted_text': str(row.get('extracted_text') or ''),
        'mime_type': str(row.get('mime_type') or '') or None,
        'byte_size': _parse_int(row.get('byte_size')),
        'parse_status': str(row.get('parse_status') or '') or None,
        'parse_error': str(row.get('parse_error') or '') or None,
        'origin': str(row.get('origin') or '') or None,
        'source_url': str(row.get('source_url') or '') or None,
        'fetched_at': _parse_datetime(row.get('fetched_at')),
    } for row in package.files]


def _clause_rows(package: PiPackage) -> list[dict[str, Any]]:
    return [{
        'clause_id': str(row.get('clause_id') or ''),
        'policy_id': str(row.get('policy_id') or ''),
        'file_id': str(row.get('file_id') or ''),
        'seq': _parse_int(row.get('seq')),
        'source_seq': _parse_int(row.get('source_seq')),
        'clause_no': str(row.get('clause_no') or '') or None,
        'char_start': _parse_int(row.get('char_start')),
        'char_end': _parse_int(row.get('char_end')),
        'text': str(row.get('text') or ''),
        'source_sha256': str(row.get('source_sha256') or '') or None,
        'origin': str(row.get('origin') or '') or None,
        'page_no': str(row.get('page_no') or '') or None,
        'path': str(row.get('path') or '') or None,
        'member_path': str(row.get('member_path') or '') or None,
    } for row in package.clauses]


def _condition_rows(package: PiPackage) -> list[dict[str, Any]]:
    return [{
        'gold_id': str(row.get('gold_id') or ''),
        'policy_id': str(row.get('policy_id') or ''),
        'candidate_id': str(row.get('candidate_id') or '') or None,
        'article_locator': str(row.get('article_locator') or '') or None,
        'authority_title': str(row.get('authority_title') or '') or None,
        'condition_kind': str(row.get('condition_kind') or '') or None,
        'condition_source_kind': str(row.get('condition_source_kind') or '') or None,
        'dedup_group': str(row.get('dedup_group') or '') or None,
        'group_key': str(row.get('group_key') or '') or None,
        'group_logic': str(row.get('group_logic') or '') or None,
        'subject': str(row.get('subject') or '') or None,
        'quote': str(row.get('quote') or ''),
        'quote_sha256': str(row.get('quote_sha256') or ''),
        'char_start': _parse_int(row.get('char_start')),
        'char_end': _parse_int(row.get('char_end')),
        'label_note': str(row.get('label_note') or '') or None,
        'field_key': str(row.get('field_key') or '') or None,
        'field_type': str(row.get('field_type') or '') or None,
        'operator': str(row.get('operator') or '') or None,
        'threshold_raw': str(row.get('threshold_raw') or '') or None,
        'threshold_unit': str(row.get('threshold_unit') or '') or None,
        'threshold_value_num': _parse_decimal(row.get('threshold_value_num')),
        'threshold_value_text': str(row.get('threshold_value_text') or '') or None,
        'threshold_value_upper_num': _parse_decimal(row.get('threshold_value_upper_num')),
        'time_basis': str(row.get('time_basis') or '') or None,
        'item_id': str(row.get('item_id') or '') or None,
    } for row in package.conditions]


def _policy_industry_rows(package: PiPackage) -> list[dict[str, Any]]:
    return [{
        'policy_id': str(row.get('policy_id') or ''),
        'industry_code': str(row.get('industry_code') or ''),
        'industry_name': str(row.get('industry_name') or '') or None,
    } for row in package.policy_industries]


def _window_rows(package: PiPackage) -> list[dict[str, Any]]:
    return [{
        'window_id': str(row.get('window_id') or ''),
        'policy_id': str(row.get('policy_id') or ''),
        'batch_no': str(row.get('batch_no') or '') or None,
        'open_at': _parse_date(row.get('open_at')),
        'close_at': _parse_date(row.get('close_at')),
    } for row in package.application_windows]


def import_package(session: Session, package: PiPackage) -> dict[str, int]:
    """在给定 Session 内导入；调用方负责 commit。"""
    policy_rows = _policy_rows(package)
    file_rows = _file_rows(package)
    clause_rows = _clause_rows(package)
    condition_rows = _condition_rows(package)
    industry_rows = _policy_industry_rows(package)
    window_rows = _window_rows(package)
    policy_ids = [row['policy_id'] for row in policy_rows]

    # 字典/来源/政策 upsert
    for row in _region_rows(package):
        session.merge(m.Region(**row))
    for row in _industry_rows(package):
        session.merge(m.Industry(**row))
    for row in _source_rows(package):
        session.merge(m.PolicySource(**row))
    for row in policy_rows:
        session.merge(m.Policy(**row))

    # 只替换本包 policy_id 的从属行，保留其他全局政策和租户业务数据
    for model in (m.PolicyClause, m.PolicyCondition, m.PolicyFile,
                  m.PolicyIndustry, m.ApplicationWindow):
        session.execute(delete(model).where(model.policy_id.in_(policy_ids)))

    if file_rows:
        session.execute(insert(m.PolicyFile), file_rows)
    if clause_rows:
        session.execute(insert(m.PolicyClause), clause_rows)
    if condition_rows:
        session.execute(insert(m.PolicyCondition), condition_rows)
    if industry_rows:
        session.execute(insert(m.PolicyIndustry), industry_rows)
    if window_rows:
        session.execute(insert(m.ApplicationWindow), window_rows)

    counts = {
        'policies': len(policy_rows),
        'files': len(file_rows),
        'clauses': len(clause_rows),
        'conditions': len(condition_rows),
        'sources': len(package.sources),
        'regions': len(package.regions),
        'industries': len(package.industries),
        'policy_industries': len(industry_rows),
        'application_windows': len(window_rows),
        'link_only': sum(1 for row in policy_rows if row['content_status'] == 'link_only'),
    }
    session.merge(m.ImportBatch(
        package_id=str(package.manifest.get('package_id') or ''),
        package_created_at=str(package.manifest.get('created_at') or ''),
        imported_at=datetime.now(),
        verify_ok=True,
        counts=counts,
    ))
    return counts


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description='导入 PI 政策数据包（幂等）')
    parser.add_argument('--package', default=str(DEFAULT_PACKAGE), help='数据包目录')
    parser.add_argument('--database-url', default=None, help='覆盖 DATABASE_URL')
    parser.add_argument('--verify-only', action='store_true', help='只校验不写库')
    args = parser.parse_args(argv)

    verification = verify_package(Path(args.package))
    if args.verify_only:
        print(json.dumps(verification, ensure_ascii=False, indent=2))
        return 0 if verification['ok'] else 1
    if not verification['ok']:
        print(json.dumps(verification, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    package = load_package(Path(args.package))
    engine = get_engine(args.database_url)
    create_schema(engine)
    session_factory = get_session_factory(engine)
    with session_factory() as session:
        counts = import_package(session, package)
        session.commit()
    print(json.dumps({
        'status': 'ok',
        'package_id': package.manifest.get('package_id'),
        'counts': counts,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
