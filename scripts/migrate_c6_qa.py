# -*- coding: utf-8 -*-
"""C6 幂等增量迁移脚本：扩展 policy_self_checks 与 qa_records。

兼容 SQLite 与 PostgreSQL 16，可重复安全执行且不丢历史行。
用法：
    python scripts/migrate_c6_qa.py
    python scripts/migrate_c6_qa.py --database-url sqlite:///...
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


def _self_check_columns() -> list[tuple[str, str]]:
    return [
        ('version_no', 'INTEGER NOT NULL DEFAULT 1'),
        ('uncertain_items', 'JSON'),
        ('note', 'TEXT'),
        ('created_by', 'VARCHAR(64)'),
    ]


def _qa_columns(dialect: str) -> list[tuple[str, str]]:
    bool_false = 'FALSE' if dialect == 'postgresql' else '0'
    return [
        ('question_type', 'VARCHAR(32)'),
        ('refused', f'BOOLEAN NOT NULL DEFAULT {bool_false}'),
        ('refusal_reason', 'VARCHAR(64)'),
        ('policy_version', 'VARCHAR(64)'),
        ('facts', 'JSON'),
        ('model_env', 'VARCHAR(64)'),
        ('model_name', 'VARCHAR(128)'),
        ('created_by', 'VARCHAR(64)'),
        ('latency_ms', 'INTEGER'),
    ]


def migrate(database_url: str | None = None) -> dict[str, list[str]]:
    """执行 C6 幂等增量迁移，返回新增列与索引清单。"""
    engine = get_engine(database_url)
    create_schema(engine)

    dialect = engine.dialect.name
    added_cols: list[str] = []
    added_indexes: list[str] = []

    with engine.begin() as conn:
        insp = inspect(conn)

        sc_cols = {c['name'] for c in insp.get_columns('policy_self_checks')}
        for col_name, col_ddl in _self_check_columns():
            if col_name not in sc_cols:
                conn.execute(text(f'ALTER TABLE policy_self_checks ADD COLUMN {col_name} {col_ddl}'))
                added_cols.append(f'policy_self_checks.{col_name}')

        qa_cols = {c['name'] for c in insp.get_columns('qa_records')}
        for col_name, col_ddl in _qa_columns(dialect):
            if col_name not in qa_cols:
                conn.execute(text(f'ALTER TABLE qa_records ADD COLUMN {col_name} {col_ddl}'))
                added_cols.append(f'qa_records.{col_name}')

        sc_indexes = {idx['name'] for idx in insp.get_indexes('policy_self_checks') if idx.get('name')}
        if 'ix_self_check_tenant_ent_pol' not in sc_indexes:
            conn.execute(text(
                'CREATE INDEX IF NOT EXISTS ix_self_check_tenant_ent_pol '
                'ON policy_self_checks (tenant_id, enterprise_id, policy_id, id)'
            ))
            added_indexes.append('ix_self_check_tenant_ent_pol')

        qa_indexes = {idx['name'] for idx in insp.get_indexes('qa_records') if idx.get('name')}
        if 'ix_qa_tenant_ent_created' not in qa_indexes:
            conn.execute(text(
                'CREATE INDEX IF NOT EXISTS ix_qa_tenant_ent_created '
                'ON qa_records (tenant_id, enterprise_id, created_at)'
            ))
            added_indexes.append('ix_qa_tenant_ent_created')
        if 'ix_qa_tenant_policy' not in qa_indexes:
            conn.execute(text(
                'CREATE INDEX IF NOT EXISTS ix_qa_tenant_policy '
                'ON qa_records (tenant_id, policy_id, id)'
            ))
            added_indexes.append('ix_qa_tenant_policy')

    return {'added_columns': added_cols, 'added_indexes': added_indexes}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='C6 幂等增量迁移：自评表与问答表扩展')
    parser.add_argument('--database-url', default=None)
    args = parser.parse_args(argv)
    result = migrate(args.database_url)
    print(f'C6 迁移完成: {result}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
