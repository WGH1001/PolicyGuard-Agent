# -*- coding: utf-8 -*-
"""C3 幂等增量迁移脚本：扩展 policy_sources 4 个检查状态列（零新建表）。

兼容 SQLite 与 PostgreSQL 16，可重复安全执行：
- 新增 last_check_status / last_check_error / last_checked_at / last_success_at；
- 对历史已有 last_checked 且 last_success_at IS NULL 的记录按 last_checked 回填基线成功时间与 ok 状态。

用法：
    python scripts/migrate_c3_sources.py
    python scripts/migrate_c3_sources.py --database-url sqlite:///...
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

from sqlalchemy import inspect, text

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.database import create_schema, get_engine  # noqa: E402


def _source_columns(dialect: str) -> list[tuple[str, str]]:
    dt_type = 'TIMESTAMP' if dialect == 'postgresql' else 'DATETIME'
    return [
        ('last_check_status', 'VARCHAR(32)'),
        ('last_check_error', 'TEXT'),
        ('last_checked_at', dt_type),
        ('last_success_at', dt_type),
    ]


def migrate(database_url: str | None = None) -> dict[str, object]:
    """执行 C3 幂等增量迁移，返回新增列与回填数量。"""
    engine = get_engine(database_url)
    create_schema(engine)

    dialect = engine.dialect.name
    added_cols: list[str] = []
    backfilled = 0

    with engine.begin() as conn:
        insp = inspect(conn)
        existing_cols = {c['name'] for c in insp.get_columns('policy_sources')}
        for col_name, col_ddl in _source_columns(dialect):
            if col_name not in existing_cols:
                conn.execute(text(f'ALTER TABLE policy_sources ADD COLUMN {col_name} {col_ddl}'))
                added_cols.append(f'policy_sources.{col_name}')

        if dialect == 'postgresql':
            res = conn.execute(text(
                "UPDATE policy_sources "
                "SET last_success_at = last_checked::timestamp, "
                "    last_checked_at = COALESCE(last_checked_at, last_checked::timestamp), "
                "    last_check_status = COALESCE(last_check_status, 'ok') "
                "WHERE last_checked IS NOT NULL AND last_success_at IS NULL"
            ))
        else:
            res = conn.execute(text(
                "UPDATE policy_sources "
                "SET last_success_at = last_checked || ' 00:00:00', "
                "    last_checked_at = COALESCE(last_checked_at, last_checked || ' 00:00:00'), "
                "    last_check_status = COALESCE(last_check_status, 'ok') "
                "WHERE last_checked IS NOT NULL AND last_success_at IS NULL"
            ))
        backfilled = int(res.rowcount or 0)

    return {'added_columns': added_cols, 'backfilled_success': backfilled}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='C3 幂等增量迁移：policy_sources 4 列扩展')
    parser.add_argument('--database-url', default=None)
    args = parser.parse_args(argv)
    result = migrate(args.database_url)
    print(f'C3 迁移完成: {result}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
