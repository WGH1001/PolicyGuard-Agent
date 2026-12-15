# -*- coding: utf-8 -*-
"""C7 幂等增量迁移脚本：扩展 watchlist_items 与 calendar_obligations。

兼容 SQLite 与 PostgreSQL 16，可重复安全执行：
- 补齐 watchlist_items 新列与 ix_watch_tenant_ent_status；
- 将历史 'watching' 状态安全归一为 'evaluating'；
- 补齐 calendar_obligations 新列、ix_calendar_tenant_ent_due 与部分唯一索引
  uq_calendar_no_win_tenant_ent_pol_type (WHERE window_id IS NULL)。

用法：
    python scripts/migrate_c7_watchlist.py
    python scripts/migrate_c7_watchlist.py --database-url sqlite:///...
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


def _watchlist_columns() -> list[tuple[str, str]]:
    return [
        ('target_deadline', 'DATE'),
        ('history', 'JSON'),
        ('acknowledged_version', 'VARCHAR(64)'),
    ]


def _calendar_columns(dialect: str) -> list[tuple[str, str]]:
    if dialect == 'postgresql':
        updated_ddl = 'TIMESTAMP NOT NULL DEFAULT NOW()'
    else:
        updated_ddl = "DATETIME NOT NULL DEFAULT '1970-01-01 00:00:00'"
    return [
        ('title', 'VARCHAR(256)'),
        ('obligation_type', "VARCHAR(32) NOT NULL DEFAULT 'opportunity_window'"),
        ('sub_type', 'VARCHAR(32)'),
        ('open_at', 'DATE'),
        ('remind_level', 'VARCHAR(16)'),
        ('source_clause_id', 'VARCHAR(160)'),
        ('updated_at', updated_ddl),
    ]


def migrate(database_url: str | None = None) -> dict[str, object]:
    """执行 C7 幂等增量迁移，返回新增列、索引及历史状态归一数量。"""
    engine = get_engine(database_url)
    create_schema(engine)

    dialect = engine.dialect.name
    added_cols: list[str] = []
    added_indexes: list[str] = []
    normalized_watching = 0

    with engine.begin() as conn:
        insp = inspect(conn)

        wl_cols = {c['name'] for c in insp.get_columns('watchlist_items')}
        for col_name, col_ddl in _watchlist_columns():
            if col_name not in wl_cols:
                conn.execute(text(f'ALTER TABLE watchlist_items ADD COLUMN {col_name} {col_ddl}'))
                added_cols.append(f'watchlist_items.{col_name}')

        cal_cols = {c['name'] for c in insp.get_columns('calendar_obligations')}
        added_cal_updated = False
        for col_name, col_ddl in _calendar_columns(dialect):
            if col_name not in cal_cols:
                conn.execute(text(f'ALTER TABLE calendar_obligations ADD COLUMN {col_name} {col_ddl}'))
                added_cols.append(f'calendar_obligations.{col_name}')
                if col_name == 'updated_at':
                    added_cal_updated = True

        if added_cal_updated and dialect != 'postgresql':
            conn.execute(text(
                "UPDATE calendar_obligations SET updated_at = created_at "
                "WHERE updated_at = '1970-01-01 00:00:00'"
            ))

        # 安全归一历史 'watching' -> 'evaluating'
        upd_res = conn.execute(text(
            "UPDATE watchlist_items SET status = 'evaluating' WHERE status = 'watching'"
        ))
        normalized_watching = int(upd_res.rowcount or 0)

        wl_indexes = {idx['name'] for idx in insp.get_indexes('watchlist_items') if idx.get('name')}
        if 'ix_watch_tenant_ent_status' not in wl_indexes:
            conn.execute(text(
                'CREATE INDEX IF NOT EXISTS ix_watch_tenant_ent_status '
                'ON watchlist_items (tenant_id, enterprise_id, status)'
            ))
            added_indexes.append('ix_watch_tenant_ent_status')

        cal_indexes = {idx['name'] for idx in insp.get_indexes('calendar_obligations') if idx.get('name')}
        if 'ix_calendar_tenant_ent_due' not in cal_indexes:
            conn.execute(text(
                'CREATE INDEX IF NOT EXISTS ix_calendar_tenant_ent_due '
                'ON calendar_obligations (tenant_id, enterprise_id, due_at)'
            ))
            added_indexes.append('ix_calendar_tenant_ent_due')

        if 'uq_calendar_no_win_tenant_ent_pol_type' not in cal_indexes:
            conn.execute(text(
                'CREATE UNIQUE INDEX IF NOT EXISTS uq_calendar_no_win_tenant_ent_pol_type '
                'ON calendar_obligations (tenant_id, enterprise_id, policy_id, obligation_type) '
                'WHERE window_id IS NULL'
            ))
            added_indexes.append('uq_calendar_no_win_tenant_ent_pol_type')

    return {
        'added_columns': added_cols,
        'added_indexes': added_indexes,
        'normalized_watching': normalized_watching,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='C7 幂等增量迁移：关注台账与申报日历表扩展')
    parser.add_argument('--database-url', default=None)
    args = parser.parse_args(argv)
    result = migrate(args.database_url)
    print(f'C7 迁移完成: {result}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
