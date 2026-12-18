# -*- coding: utf-8 -*-
"""C9.9 幂等数据库迁移脚本：补齐全国 GB/T 2260 标准省市行政区划（兼容 SQLite 与 PG16）。

纪律：
- 仅读取 config/china_regions.json 并插入库中缺失的 region_code；
- 绝不覆写既有 regions 行，保护存量政策与区县自定义别名；
- 本模块严禁 print() 输出。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, inspect

from backend.database import get_engine, get_session_factory
from backend.models import Region

DEFAULT_REGIONS_FILE = ROOT / 'config' / 'china_regions.json'


def load_china_regions(config_path: Optional[Path] = None) -> list[dict]:
    path = Path(config_path) if config_path is not None else DEFAULT_REGIONS_FILE
    if not path.is_file():
        raise FileNotFoundError(f'缺少标准行政区划数据文件：{path}')
    raw = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(raw, list):
        raise ValueError('china_regions.json 必须为 JSON 数组')
    return raw


def migrate(engine=None, *, regions_path: Optional[Path] = None) -> dict:
    owns_engine = False
    if isinstance(engine, str):
        eng = create_engine(engine)
        owns_engine = True
    else:
        eng = engine or get_engine()

    report = {
        'dialect': eng.dialect.name,
        'regions_table_created': False,
        'inserted': 0,
        'skipped': 0,
        'total_after': 0,
    }
    try:
        insp = inspect(eng)
        if 'regions' not in set(insp.get_table_names()):
            Region.__table__.create(bind=eng, checkfirst=True)
            report['regions_table_created'] = True

        items = load_china_regions(regions_path)
        sf = get_session_factory(eng)
        with sf() as session:
            existing_codes = {
                str(r[0]).strip()
                for r in session.query(Region.region_code).all()
                if r[0]
            }
            for item in items:
                if not isinstance(item, dict):
                    continue
                code = str(item.get('region_code') or '').strip()
                name = str(item.get('region_name') or '').strip()
                if not code or not name:
                    continue
                if code in existing_codes:
                    report['skipped'] += 1
                    continue
                parent_raw = item.get('parent_code')
                parent_code = str(parent_raw).strip() if parent_raw else None
                aliases_raw = item.get('aliases')
                aliases = str(aliases_raw).strip() if aliases_raw else None
                level = str(item.get('level') or '').strip() or None
                session.add(Region(
                    region_code=code,
                    region_name=name,
                    parent_code=parent_code,
                    level=level,
                    aliases=aliases,
                ))
                existing_codes.add(code)
                report['inserted'] += 1
            if report['inserted'] > 0:
                session.commit()
            report['total_after'] = int(session.query(Region).count())
    finally:
        if owns_engine:
            eng.dispose()

    return report


def main() -> int:
    result = migrate()
    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
