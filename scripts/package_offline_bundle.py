# -*- coding: utf-8 -*-
"""C9/C9.8 · 离线生产部署包构建脚本（白名单资产采集 + 5 镜像导出 + SHA256SUMS）。

严禁将 .env / .git / data/pgdata / data/uploads / tests / node_modules 打包进离线交付物。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.version import APP_VERSION

_FORBIDDEN_PARTS = frozenset({
    '.env',
    '.git',
    '.idea',
    '.workbuddy',
    '.venv',
    '__pycache__',
    'node_modules',
    '.pytest_cache',
    'pgdata',
    'uploads',
    'discovery_cache',
    'qa_attachments',
    'tests',
})
_FLAT_ROOT_SCRIPTS = ('install.sh', 'ctl.sh', 'uninstall.sh')


def _is_forbidden(rel_posix: str) -> bool:
    parts = Path(rel_posix).parts
    if not parts:
        return True
    for part in parts:
        if part in _FORBIDDEN_PARTS:
            return True
    if rel_posix.endswith(('.pyc', '.pyo', '.db', '.db-wal', '.db-shm')):
        return True
    return False


def collect_bundle_entries(root: Path = ROOT) -> list[tuple[Path, str, int]]:
    """按严格白名单收集 (源路径, 包内相对POSIX路径, 文件权限mode)。"""
    entries: list[tuple[Path, str, int]] = []
    seen_arc: set[str] = set()

    def _add_file(src: Path, arc: str, mode: int = 0o644) -> None:
        arc_norm = arc.replace('\\', '/')
        if _is_forbidden(arc_norm):
            raise RuntimeError(f'禁止打入离线包的文件路径：{arc_norm}')
        if arc_norm in seen_arc:
            return
        seen_arc.add(arc_norm)
        entries.append((src, arc_norm, mode))

    def _add_tree(dir_path: Path, prefix: str) -> None:
        if not dir_path.is_dir():
            return
        for item in sorted(dir_path.rglob('*')):
            if not item.is_file():
                continue
            rel = item.relative_to(dir_path).as_posix()
            arc = f'{prefix}/{rel}'
            if _is_forbidden(arc):
                continue
            mode = 0o755 if item.suffix == '.sh' else 0o644
            _add_file(item, arc, mode)

    for single in ('docker-compose.yml', 'docker-compose.prod.yml'):
        p = root / single
        if p.is_file():
            _add_file(p, single, 0o644)

    for folder in (
        'config',
        'deploy',
        'frontend/dist',
        'scripts',
        'data/migration/pi_export_20261211',
        'data/migration/beijing_2027_batch',
    ):
        _add_tree(root / folder, folder)

    ops_doc = root / 'docs' / 'ops' / '内网生产部署手册.md'
    if ops_doc.is_file():
        _add_file(ops_doc, 'docs/ops/内网生产部署手册.md', 0o644)

    for script_name in _FLAT_ROOT_SCRIPTS:
        src = root / 'deploy' / script_name
        if src.is_file():
            _add_file(src, script_name, 0o755)

    return entries


def _export_images(images: list[tuple[str, str]], images_dir: Path) -> list[dict[str, str]]:
    images_dir.mkdir(parents=True, exist_ok=True)
    exported: list[dict[str, str]] = []
    for image_ref, filename in images:
        out_path = images_dir / filename
        proc = subprocess.run(
            ['docker', 'save', image_ref],
            check=True,
            capture_output=True,
        )
        import gzip

        gz_bytes = gzip.compress(proc.stdout, compresslevel=6)
        out_path.write_bytes(gz_bytes)
        sha = hashlib.sha256(gz_bytes).hexdigest()
        exported.append({'image': image_ref, 'file': f'images/{filename}', 'sha256': sha})
    return exported


def build_offline_bundle(
    *,
    root: Path = ROOT,
    version: Optional[str] = None,
    output_dir: Optional[Path] = None,
    skip_images: bool = False,
    dry_run: bool = False,
) -> dict:
    ver = (version or APP_VERSION).strip() or APP_VERSION
    out_root = Path(output_dir) if output_dir else (root / 'dist' / 'offline')
    bundle_name = f'policyguard-offline-deploy-{ver}.tar.gz'
    bundle_path = out_root / bundle_name

    dist_index = root / 'frontend' / 'dist' / 'index.html'
    if not dist_index.is_file():
        raise RuntimeError('缺少 frontend/dist/index.html，请先执行 cd frontend && npm run build')

    entries = collect_bundle_entries(root)
    images_spec = [
        (f'policyguard-agent:{ver}', f'policyguard-app-{ver}.tar.gz'),
        ('postgres:16-alpine', 'postgres-16-alpine.tar.gz'),
        ('redis:7-alpine', 'redis-7-alpine.tar.gz'),
        ('nginx:alpine', 'nginx-alpine.tar.gz'),
        ('docker.io/searxng/searxng:latest', 'searxng-latest.tar.gz'),
    ]

    if dry_run:
        return {
            'ok': True,
            'dry_run': True,
            'version': ver,
            'bundle_name': bundle_name,
            'bundle_path': str(bundle_path),
            'entry_count': len(entries),
            'included_files': [arc for _, arc, _ in entries],
            'excluded_patterns': sorted(_FORBIDDEN_PARTS),
            'images': [] if skip_images else [{'image': r, 'file': f'images/{fn}'} for r, fn in images_spec],
        }

    out_root.mkdir(parents=True, exist_ok=True)
    exported_images: list[dict[str, str]] = []
    temp_images_dir = out_root / '_images_tmp'
    try:
        if not skip_images:
            exported_images = _export_images(images_spec, temp_images_dir)

        checksum_lines: list[str] = []
        with tarfile.open(bundle_path, 'w:gz') as tf:
            for src, arc, mode in entries:
                raw = src.read_bytes()
                if arc.endswith('.sh'):
                    raw = raw.replace(b'\r\n', b'\n')
                info = tarfile.TarInfo(name=arc)
                info.size = len(raw)
                info.mode = mode
                tf.addfile(info, io.BytesIO(raw))
                checksum_lines.append(f'{hashlib.sha256(raw).hexdigest()}  {arc}')

            for img in exported_images:
                img_path = temp_images_dir / Path(img['file']).name
                raw = img_path.read_bytes()
                info = tarfile.TarInfo(name=img['file'])
                info.size = len(raw)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(raw))
                checksum_lines.append(f'{img["sha256"]}  {img["file"]}')

            sha_bytes = ('\n'.join(checksum_lines) + '\n').encode('utf-8')
            sha_info = tarfile.TarInfo(name='SHA256SUMS')
            sha_info.size = len(sha_bytes)
            sha_info.mode = 0o644
            tf.addfile(sha_info, io.BytesIO(sha_bytes))
    finally:
        if temp_images_dir.is_dir():
            for child in temp_images_dir.glob('*'):
                child.unlink(missing_ok=True)
            temp_images_dir.rmdir()

    return {
        'ok': True,
        'dry_run': False,
        'version': ver,
        'bundle_name': bundle_name,
        'bundle_path': str(bundle_path),
        'entry_count': len(entries),
        'image_count': len(exported_images),
        'bundle_sha256': hashlib.sha256(bundle_path.read_bytes()).hexdigest(),
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description='策衡离线生产部署包打包工具')
    parser.add_argument('--version', type=str, default=None, help='版本号（默认读 backend/version.py）')
    parser.add_argument('--output-dir', type=str, default=None, help='输出目录（默认 dist/offline）')
    parser.add_argument('--skip-images', action='store_true', help='跳过 docker save 导出镜像')
    parser.add_argument('--dry-run', action='store_true', help='仅输出清单与预检，不实际写出打包文件')
    args = parser.parse_args(argv)

    result = build_offline_bundle(
        version=args.version,
        output_dir=(Path(args.output_dir) if args.output_dir else None),
        skip_images=args.skip_images,
        dry_run=args.dry_run,
    )
    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
