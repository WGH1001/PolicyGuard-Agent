# -*- coding: utf-8 -*-
"""D1 · beijing_2027_batch → PolicyGuard 全局政策库幂等增量导入脚本。

用法：
    python scripts/import_beijing_2027.py --verify-only
    python scripts/import_beijing_2027.py
    python scripts/import_beijing_2027.py --package-dir data/migration/beijing_2027_batch --database-url postgresql+psycopg2://...

规则：
1. 导入前强校验 manifest SHA、政策 raw_text SHA、文件 sha256/extracted_sha256、
   条款精确切片坐标、region_code/policy_type 标准字典对齐；任一失败中止；
2. 不改动 pi_export_20261211 的 167 篇基线政策，也不写任何租户业务表；
3. 按 package 内 policy_id 幂等 upsert，写独立 ImportBatch(package_id='beijing_2027_batch')。
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import sys
from typing import Any, Optional

from sqlalchemy import delete
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import models as m  # noqa: E402
from backend.database import create_schema, get_engine, get_session_factory  # noqa: E402
from backend.services.dictionary import ALLOWED_POLICY_TYPES  # noqa: E402

DEFAULT_PACKAGE = ROOT / 'data' / 'migration' / 'beijing_2027_batch'
ALLOWED_REGION_CODES = frozenset({'000000', '110000'})


class IncrementalPackageError(RuntimeError):
    """增量数据包校验失败。"""


@dataclass
class IncrementalPackage:
    root: Path
    package_id: str
    manifest: dict[str, Any]
    verify: dict[str, Any]
    sources: list[dict[str, Any]]
    policies: list[dict[str, Any]]
    files: list[dict[str, Any]]
    clauses: list[dict[str, Any]]
    policy_industries: list[dict[str, Any]]
    application_windows: list[dict[str, Any]]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _parse_date(raw: Any) -> Optional[date]:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    return date.fromisoformat(cleaned[:10])


def _parse_dt(raw: Any) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    return datetime.fromisoformat(cleaned.replace('Z', ''))


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise IncrementalPackageError(f'缺少文件：{path}')
    return json.loads(path.read_text(encoding='utf-8'))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise IncrementalPackageError(f'缺少文件：{path}')
    rows: list[dict[str, Any]] = []
    with path.open('r', encoding='utf-8') as handle:
        for line_no, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise IncrementalPackageError(f'{path.name} 第 {line_no} 行 JSON 非法：{exc}') from exc
    return rows


def load_package(package_dir: Path = DEFAULT_PACKAGE) -> IncrementalPackage:
    manifest = _read_json(package_dir / 'manifest.json')
    verify = _read_json(package_dir / 'VERIFY.json')
    return IncrementalPackage(
        root=package_dir,
        package_id=str(manifest.get('package_id') or 'beijing_2027_batch'),
        manifest=manifest,
        verify=verify,
        sources=_read_jsonl(package_dir / 'sources.jsonl'),
        policies=_read_jsonl(package_dir / 'policies.jsonl'),
        files=_read_jsonl(package_dir / 'files.jsonl'),
        clauses=_read_jsonl(package_dir / 'clauses.jsonl'),
        policy_industries=_read_jsonl(package_dir / 'policy_industries.jsonl'),
        application_windows=_read_jsonl(package_dir / 'application_windows.jsonl'),
    )


def verify_package(package_dir: Path = DEFAULT_PACKAGE) -> dict[str, Any]:
    problems: list[str] = []
    try:
        pkg = load_package(package_dir)
    except IncrementalPackageError as exc:
        return {'ok': False, 'problems': [str(exc)], 'counts': {}}

    if not pkg.verify.get('ok'):
        problems.append('VERIFY.json ok 不为 true')

    manifest_files = pkg.manifest.get('files') or {}
    for rel_path, meta in manifest_files.items():
        target = package_dir / rel_path
        if not target.is_file():
            problems.append(f'manifest 文件缺失：{rel_path}')
            continue
        raw = target.read_bytes()
        if _sha256_bytes(raw) != meta.get('sha256'):
            problems.append(f'manifest SHA 不一致：{rel_path}')
        if len(raw) != meta.get('byte_size'):
            problems.append(f'manifest 字节数不一致：{rel_path}')

    policies_by_id: dict[str, dict[str, Any]] = {}
    for pol in pkg.policies:
        pid = str(pol.get('policy_id') or '')
        if not pid:
            problems.append('政策缺少 policy_id')
            continue
        policies_by_id[pid] = pol
        if pol.get('region_code') not in ALLOWED_REGION_CODES:
            problems.append(f'{pid}: 非法 region_code={pol.get("region_code")}')
        if pol.get('policy_type') not in ALLOWED_POLICY_TYPES:
            problems.append(f'{pid}: 非标准 policy_type={pol.get("policy_type")}')
        if pol.get('content_status') != 'full_text' or not pol.get('auto_interpretation_enabled'):
            problems.append(f'{pid}: 必须为 full_text 且 auto_interpretation_enabled=True')
        raw_text = pol.get('raw_text') or ''
        if not raw_text.strip():
            problems.append(f'{pid}: 正文为空')
        elif _sha256_text(raw_text) != pol.get('raw_text_sha256'):
            problems.append(f'{pid}: raw_text SHA 不一致')

    files_by_id: dict[str, dict[str, Any]] = {}
    for f_row in pkg.files:
        fid = str(f_row.get('file_id') or '')
        pid = str(f_row.get('policy_id') or '')
        if pid not in policies_by_id:
            problems.append(f'文件 {fid} 引用未知政策 {pid}')
            continue
        files_by_id[fid] = f_row
        raw_path = package_dir / 'raw_files' / str(f_row.get('storage_key') or '')
        if not raw_path.is_file():
            problems.append(f'原始文件缺失：{raw_path}')
            continue
        raw_bytes = raw_path.read_bytes()
        digest = _sha256_bytes(raw_bytes)
        if digest != f_row.get('sha256'):
            problems.append(f'{fid}: sha256 不一致')
        if f_row.get('extracted_sha256') != f_row.get('sha256'):
            problems.append(f'{fid}: extracted_sha256 必须与 sha256 同值')

    for cl in pkg.clauses:
        cid = str(cl.get('clause_id') or '')
        fid = str(cl.get('file_id') or '')
        f_row = files_by_id.get(fid)
        if f_row is None:
            problems.append(f'条款 {cid} 引用未知文件 {fid}')
            continue
        extracted = f_row.get('extracted_text') or ''
        start = int(cl.get('char_start', -1))
        end = int(cl.get('char_end', -1))
        if not (0 <= start < end <= len(extracted)):
            problems.append(f'条款 {cid} 坐标越界：[{start}, {end})')
            continue
        if extracted[start:end] != cl.get('text'):
            problems.append(f'条款 {cid} 文本不等于源切片')
        if cl.get('source_sha256') != f_row.get('sha256'):
            problems.append(f'条款 {cid} source_sha256 与文件 sha256 不一致')

    return {
        'ok': len(problems) == 0,
        'package_id': pkg.package_id,
        'problems': problems,
        'counts': {
            'sources': len(pkg.sources),
            'policies': len(pkg.policies),
            'files': len(pkg.files),
            'clauses': len(pkg.clauses),
            'policy_industries': len(pkg.policy_industries),
            'application_windows': len(pkg.application_windows),
            'manifest_files': len(manifest_files),
        },
    }


def import_package(session: Session, pkg: IncrementalPackage) -> dict[str, Any]:
    """幂等导入增量包到全局政策库，不改动 baseline 或租户业务表。"""
    # 确保所需地区与行业字典存在
    existing_regions = {r[0] for r in session.query(m.Region.region_code).all()}
    for rcode, rname in (('000000', '全国'), ('110000', '北京市')):
        if rcode not in existing_regions:
            session.add(m.Region(
                region_code=rcode,
                region_name=rname,
                parent_code=None if rcode == '000000' else '000000',
                level='national' if rcode == '000000' else 'provincial',
            ))
    session.flush()

    industry_names = dict(session.query(m.Industry.industry_code, m.Industry.industry_name).all())

    for src in pkg.sources:
        session.merge(m.PolicySource(
            source_id=src['source_id'],
            source_name=src['source_name'],
            source_type=src.get('source_type'),
            publisher=src.get('publisher'),
            source_url=src.get('source_url'),
            access_mode=src.get('access_mode'),
            level=src.get('level'),
            region_scope=src.get('region_scope'),
            status=src.get('status') or 'active',
            update_frequency=src.get('update_frequency'),
            last_checked=_parse_date(src.get('last_checked')),
            origin=src.get('origin') or pkg.package_id,
        ))
    session.flush()

    target_policy_ids = [str(p['policy_id']) for p in pkg.policies]
    if target_policy_ids:
        # 幂等：先替换本包政策的子表，再 upsert 主表
        for model_cls in (m.ApplicationWindow, m.PolicyIndustry, m.PolicyClause, m.PolicyFile):
            session.execute(delete(model_cls).where(model_cls.policy_id.in_(target_policy_ids)))
        session.flush()

    for pol in pkg.policies:
        session.merge(m.Policy(
            policy_id=pol['policy_id'],
            title=pol['title'],
            issuer=pol.get('issuer'),
            document_no=pol.get('document_no'),
            policy_type=pol['policy_type'],
            source_id=pol.get('source_id'),
            source_url=pol.get('source_url'),
            region_code=pol['region_code'],
            region_name=pol.get('region_name'),
            published_at=_parse_date(pol.get('published_at')),
            effective_from=_parse_date(pol.get('effective_from')),
            effective_to=_parse_date(pol.get('effective_to')),
            deadline=_parse_date(pol.get('deadline')),
            status=pol.get('status') or 'active',
            review_status=pol.get('review_status') or 'verified_source',
            origin=pol.get('origin') or pkg.package_id,
            raw_text=pol['raw_text'],
            raw_text_available=True,
            raw_text_sha256=pol['raw_text_sha256'],
            content_status='full_text',
            body_status_label=None,
            auto_interpretation_enabled=True,
            last_verified_at=datetime.now(),
        ))
    session.flush()

    for f_row in pkg.files:
        session.add(m.PolicyFile(
            file_id=f_row['file_id'],
            policy_id=f_row['policy_id'],
            role=f_row.get('role') or 'body',
            storage_key=f_row['storage_key'],
            sha256=f_row['sha256'],
            extracted_sha256=f_row['extracted_sha256'],
            extracted_text=f_row['extracted_text'],
            mime_type=f_row.get('mime_type'),
            byte_size=f_row.get('byte_size'),
            parse_status=f_row.get('parse_status') or 'parsed',
            parse_error=f_row.get('parse_error'),
            origin=f_row.get('origin') or pkg.package_id,
            source_url=f_row.get('source_url'),
            fetched_at=_parse_dt(f_row.get('fetched_at')) or datetime.now(),
        ))
    session.flush()

    for cl in pkg.clauses:
        session.add(m.PolicyClause(
            clause_id=cl['clause_id'],
            policy_id=cl['policy_id'],
            file_id=cl['file_id'],
            seq=int(cl['seq']),
            source_seq=int(cl.get('source_seq') or cl['seq']),
            clause_no=cl.get('clause_no'),
            char_start=int(cl['char_start']),
            char_end=int(cl['char_end']),
            text=cl['text'],
            source_sha256=cl['source_sha256'],
            origin=cl.get('origin') or pkg.package_id,
            page_no=cl.get('page_no'),
            path=cl.get('path'),
            member_path=cl.get('member_path'),
        ))

    seen_pi: set[tuple[str, str]] = set()
    for pi in pkg.policy_industries:
        key = (str(pi['policy_id']), str(pi['industry_code']))
        if key in seen_pi or key[1] not in industry_names:
            continue
        seen_pi.add(key)
        session.add(m.PolicyIndustry(
            policy_id=key[0],
            industry_code=key[1],
            industry_name=industry_names.get(key[1]),
        ))

    for win in pkg.application_windows:
        session.add(m.ApplicationWindow(
            window_id=win['window_id'],
            policy_id=win['policy_id'],
            batch_no=win.get('batch_no'),
            open_at=_parse_date(win.get('open_at')),
            close_at=_parse_date(win.get('close_at')),
        ))

    counts = {
        'sources': len(pkg.sources),
        'policies': len(pkg.policies),
        'files': len(pkg.files),
        'clauses': len(pkg.clauses),
        'policy_industries': len(seen_pi),
        'application_windows': len(pkg.application_windows),
    }
    session.merge(m.ImportBatch(
        package_id=pkg.package_id,
        package_created_at=str(pkg.manifest.get('created_at') or ''),
        imported_at=datetime.now(),
        verify_ok=True,
        counts=counts,
    ))
    session.flush()
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='D1 北京/国家 2026–2027 增量政策包幂等导入')
    parser.add_argument('--package-dir', type=Path, default=DEFAULT_PACKAGE)
    parser.add_argument('--database-url', default=None)
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args(argv)

    result = verify_package(args.package_dir)
    if not result['ok']:
        print('增量包校验失败：', file=sys.stderr)
        for p in result['problems'][:20]:
            print(f'  - {p}', file=sys.stderr)
        return 1

    print(f"校验通过 [{result['package_id']}]: {result['counts']}")
    if args.verify_only:
        return 0

    pkg = load_package(args.package_dir)
    engine = get_engine(args.database_url)
    create_schema(engine)
    SessionLocal = get_session_factory(engine)
    with SessionLocal() as session:
        counts = import_package(session, pkg)
        session.commit()
    print(f"增量导入完成 [{pkg.package_id}]: {counts}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
