# -*- coding: utf-8 -*-
"""C9.11 幂等数据库迁移脚本（兼容 SQLite 与 PostgreSQL 16）。

变更内容：
1. qa_records 幂等新增可空列 attachments_json（JSON）；
2. 幂等创建 qa_attachments 表及索引。
本模块严禁向标准输出打印调试信息。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, inspect, text

from backend.database import get_engine
from backend.models import QaAttachment


def migrate(engine=None) -> dict:
    owns_engine = False
    if isinstance(engine, str):
        eng = create_engine(engine)
        owns_engine = True
    else:
        eng = engine or get_engine()

    report = {
        'ok': True,
        'dialect': eng.dialect.name,
        'qa_records_attachments_json_added': False,
        'qa_attachments_table_created': False,
        'qa_attachments_indexes_added': [],
    }
    try:
        insp = inspect(eng)
        tables = set(insp.get_table_names())

        if 'qa_records' in tables:
            existing_cols = {
                str(c.get('name') or '').strip()
                for c in insp.get_columns('qa_records')
            }
            if 'attachments_json' not in existing_cols:
                with eng.begin() as conn:
                    conn.execute(
                        text('ALTER TABLE qa_records ADD COLUMN attachments_json JSON NULL')
                    )
                report['qa_records_attachments_json_added'] = True

        if 'qa_attachments' not in tables:
            QaAttachment.__table__.create(bind=eng, checkfirst=True)
            report['qa_attachments_table_created'] = True
        else:
            existing_idx = {
                idx.get('name')
                for idx in insp.get_indexes('qa_attachments')
                if idx.get('name')
            }
            for idx in QaAttachment.__table__.indexes:
                if idx.name and idx.name not in existing_idx:
                    idx.create(bind=eng, checkfirst=True)
                    report['qa_attachments_indexes_added'].append(idx.name)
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
