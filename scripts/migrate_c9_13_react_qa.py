# -*- coding: utf-8 -*-
"""C9.13 幂等数据库迁移脚本（兼容 SQLite 与 PostgreSQL 16）。

变更内容：
1. 幂等为 qa_records 新增可空 JSON 列 react_steps_json 与 suggested_questions_json；
2. 历史记录保持 NULL（序列化输出 []），零数据丢失。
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
        'react_steps_json_added': False,
        'suggested_questions_json_added': False,
    }
    try:
        insp = inspect(eng)
        tables = set(insp.get_table_names())
        if 'qa_records' in tables:
            existing_cols = {
                str(c.get('name') or '').strip()
                for c in insp.get_columns('qa_records')
            }
            with eng.begin() as conn:
                if 'react_steps_json' not in existing_cols:
                    conn.execute(text('ALTER TABLE qa_records ADD COLUMN react_steps_json JSON NULL'))
                    report['react_steps_json_added'] = True
                if 'suggested_questions_json' not in existing_cols:
                    conn.execute(text('ALTER TABLE qa_records ADD COLUMN suggested_questions_json JSON NULL'))
                    report['suggested_questions_json_added'] = True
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
