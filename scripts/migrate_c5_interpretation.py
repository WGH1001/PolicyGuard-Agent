# -*- coding: utf-8 -*-
"""C5 幂等增量迁移脚本：新建 policy_interpretations 并扩展 policy_review_tasks。

兼容 SQLite 与 PostgreSQL 16，可重复安全执行且不丢历史行。
用法：
    python scripts/migrate_c5_interpretation.py
    python scripts/migrate_c5_interpretation.py --database-url sqlite:///...
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
from uuid import uuid4

from sqlalchemy import inspect, text

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.database import create_schema, get_engine  # noqa: E402


def _add_columns_sql(dialect: str) -> list[tuple[str, str]]:
    json_type = 'JSON'
    dt_type = 'TIMESTAMP' if dialect == 'postgresql' else 'DATETIME'
    return [
        ('review_code', 'VARCHAR(64)'),
        ('review_type', "VARCHAR(48) NOT NULL DEFAULT 'citation_validation_failed'"),
        ('risk_level', "VARCHAR(16) NOT NULL DEFAULT 'high'"),
        ('summary', json_type),
        ('interpretation_id', 'INTEGER'),
        ('tenant_id', 'INTEGER'),
        ('enterprise_id', 'INTEGER'),
        ('history', json_type),
        ('updated_at', dt_type),
    ]


def migrate(database_url: str | None = None) -> dict[str, list[str]]:
    """执行 C5 幂等增量迁移，返回新增列与索引清单。"""
    engine = get_engine(database_url)
    create_schema(engine)

    dialect = engine.dialect.name
    added_cols: list[str] = []
    added_indexes: list[str] = []

    with engine.begin() as conn:
        insp = inspect(conn)
        existing_cols = {c['name'] for c in insp.get_columns('policy_review_tasks')}
        for col_name, col_ddl in _add_columns_sql(dialect):
            if col_name not in existing_cols:
                conn.execute(text(f'ALTER TABLE policy_review_tasks ADD COLUMN {col_name} {col_ddl}'))
                added_cols.append(col_name)

        # 为历史空 review_code 回填唯一编号（不覆盖已有值）
        rows = conn.execute(
            text('SELECT id FROM policy_review_tasks WHERE review_code IS NULL OR review_code = \'\'')
        ).fetchall()
        for (row_id,) in rows:
            conn.execute(
                text('UPDATE policy_review_tasks SET review_code = :code WHERE id = :rid'),
                {'code': f'REV-LEGACY-{row_id}-{uuid4().hex[:8]}', 'rid': row_id},
            )

        existing_indexes = {idx['name'] for idx in insp.get_indexes('policy_review_tasks') if idx.get('name')}
        if 'ix_review_type_status' not in existing_indexes:
            conn.execute(text(
                'CREATE INDEX IF NOT EXISTS ix_review_type_status '
                'ON policy_review_tasks (review_type, status)'
            ))
            added_indexes.append('ix_review_type_status')
        if 'uq_review_code' not in existing_indexes:
            conn.execute(text(
                'CREATE UNIQUE INDEX IF NOT EXISTS uq_review_code '
                'ON policy_review_tasks (review_code)'
            ))
            added_indexes.append('uq_review_code')

        interp_indexes = {idx['name'] for idx in insp.get_indexes('policy_interpretations') if idx.get('name')}
        if 'ix_interp_tenant_ent_pol_curr' not in interp_indexes:
            conn.execute(text(
                'CREATE INDEX IF NOT EXISTS ix_interp_tenant_ent_pol_curr '
                'ON policy_interpretations (tenant_id, enterprise_id, policy_id, is_current)'
            ))
            added_indexes.append('ix_interp_tenant_ent_pol_curr')
        if 'ix_interp_pol_status' not in interp_indexes:
            conn.execute(text(
                'CREATE INDEX IF NOT EXISTS ix_interp_pol_status '
                'ON policy_interpretations (policy_id, status)'
            ))
            added_indexes.append('ix_interp_pol_status')

    return {'added_columns': added_cols, 'added_indexes': added_indexes}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='C5 幂等增量迁移：解读表与复核表扩展')
    parser.add_argument('--database-url', default=None)
    args = parser.parse_args(argv)
    result = migrate(args.database_url)
    print(f'C5 迁移完成: {result}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
