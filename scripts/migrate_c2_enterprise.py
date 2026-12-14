# -*- coding: utf-8 -*-
"""C2 幂等数据库迁移脚本（兼容 SQLite 与 PostgreSQL 16）。

为既有 C1 库补齐：
- enterprises: is_active, archived_at 及索引 ix_enterprise_tenant_archived,
  ix_enterprise_tenant_active, 部分唯一索引 uq_enterprise_tenant_single_active
- enterprise_profiles: policy_types, provenance

生产禁止丢数据；重复执行幂等不报错。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sqlalchemy import inspect, text

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.database import create_schema, get_engine


def migrate_c2_enterprise(engine=None) -> dict:
    """执行 C2 企业画像表增量迁移，返回新增列与索引清单。"""
    eng = create_schema(engine or get_engine())
    dialect = eng.dialect.name
    added_columns: list[str] = []
    created_indexes: list[str] = []

    with eng.begin() as conn:
        inspector = inspect(conn)
        ent_cols = {c['name'] for c in inspector.get_columns('enterprises')}
        prof_cols = {c['name'] for c in inspector.get_columns('enterprise_profiles')}

        if 'is_active' not in ent_cols:
            if dialect == 'postgresql':
                conn.execute(text(
                    'ALTER TABLE enterprises ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT FALSE'
                ))
            else:
                conn.execute(text(
                    'ALTER TABLE enterprises ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 0'
                ))
            added_columns.append('enterprises.is_active')

        if 'archived_at' not in ent_cols:
            col_type = 'TIMESTAMP' if dialect == 'postgresql' else 'DATETIME'
            conn.execute(text(
                f'ALTER TABLE enterprises ADD COLUMN archived_at {col_type} NULL'
            ))
            added_columns.append('enterprises.archived_at')

        if 'policy_types' not in prof_cols:
            conn.execute(text(
                'ALTER TABLE enterprise_profiles ADD COLUMN policy_types JSON NULL'
            ))
            added_columns.append('enterprise_profiles.policy_types')

        if 'provenance' not in prof_cols:
            conn.execute(text(
                'ALTER TABLE enterprise_profiles ADD COLUMN provenance JSON NULL'
            ))
            added_columns.append('enterprise_profiles.provenance')

        ent_indexes = {idx['name'] for idx in inspector.get_indexes('enterprises')}

        if 'ix_enterprise_tenant_archived' not in ent_indexes:
            conn.execute(text(
                'CREATE INDEX IF NOT EXISTS ix_enterprise_tenant_archived '
                'ON enterprises (tenant_id, archived_at)'
            ))
            created_indexes.append('ix_enterprise_tenant_archived')

        if 'ix_enterprise_tenant_active' not in ent_indexes:
            conn.execute(text(
                'CREATE INDEX IF NOT EXISTS ix_enterprise_tenant_active '
                'ON enterprises (tenant_id, is_active)'
            ))
            created_indexes.append('ix_enterprise_tenant_active')

        if 'uq_enterprise_tenant_single_active' not in ent_indexes:
            where_clause = (
                'is_active = true AND archived_at IS NULL'
                if dialect == 'postgresql'
                else 'is_active = 1 AND archived_at IS NULL'
            )
            conn.execute(text(
                'CREATE UNIQUE INDEX IF NOT EXISTS uq_enterprise_tenant_single_active '
                f'ON enterprises (tenant_id) WHERE {where_clause}'
            ))
            created_indexes.append('uq_enterprise_tenant_single_active')

    return {
        'dialect': dialect,
        'added_columns': added_columns,
        'created_indexes': created_indexes,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='C2 企业画像增量迁移（幂等）')
    parser.add_argument('--database-url', default=None, help='可选数据库连接串')
    args = parser.parse_args(argv)

    engine = get_engine(args.database_url)
    result = migrate_c2_enterprise(engine)
    print(
        f"C2 迁移完成 [{result['dialect']}]: "
        f"新增列={result['added_columns'] or '无'}, "
        f"新增索引={result['created_indexes'] or '无'}"
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
