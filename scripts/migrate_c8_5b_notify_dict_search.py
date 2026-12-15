# -*- coding: utf-8 -*-
"""C8.5b 幂等数据库迁移脚本（兼容 SQLite 与 PostgreSQL 16）。

变更内容：
1. 新建 user_notifications 表及索引 (tenant_id, recipient_user_id, is_read, created_at)、dedupe_key；
2. 新建 tenant_dictionaries 表及联合唯一约束 uq_tenant_dict_type_code(tenant_id, dict_type, code)；
3. users 表幂等新增 department_code VARCHAR(64) 与 position_code VARCHAR(64) 列。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import inspect, text

from backend.database import get_engine
from backend.models import TenantDictionary, UserNotification


def migrate(engine=None) -> dict:
    eng = engine or get_engine()
    report = {
        'dialect': eng.dialect.name,
        'user_notifications_table_created': False,
        'tenant_dictionaries_table_created': False,
        'users_department_code_added': False,
        'users_position_code_added': False,
    }

    insp = inspect(eng)
    tables = set(insp.get_table_names())

    if 'user_notifications' not in tables:
        UserNotification.__table__.create(bind=eng, checkfirst=True)
        report['user_notifications_table_created'] = True

    if 'tenant_dictionaries' not in tables:
        TenantDictionary.__table__.create(bind=eng, checkfirst=True)
        report['tenant_dictionaries_table_created'] = True

    insp = inspect(eng)
    user_cols = {col['name'] for col in insp.get_columns('users')}
    with eng.begin() as conn:
        for col_name, report_key in (
            ('department_code', 'users_department_code_added'),
            ('position_code', 'users_position_code_added'),
        ):
            if col_name not in user_cols:
                if eng.dialect.name == 'postgresql':
                    conn.execute(text(f'ALTER TABLE users ADD COLUMN IF NOT EXISTS {col_name} VARCHAR(64)'))
                else:
                    conn.execute(text(f'ALTER TABLE users ADD COLUMN {col_name} VARCHAR(64)'))
                report[report_key] = True

    return report


def main() -> int:
    result = migrate()
    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
