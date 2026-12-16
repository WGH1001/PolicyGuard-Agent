# -*- coding: utf-8 -*-
"""C9.5 幂等数据库迁移脚本（兼容 SQLite 与 PostgreSQL 16）。

变更内容：
1. 新建 llm_usage_logs 表及租户/用户/模块/对象/模型/时间索引。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import inspect

from backend.database import get_engine
from backend.models import LlmUsageLog


def migrate(engine=None) -> dict:
    eng = engine or get_engine()
    report = {
        'dialect': eng.dialect.name,
        'llm_usage_logs_table_created': False,
    }

    insp = inspect(eng)
    tables = set(insp.get_table_names())
    if 'llm_usage_logs' not in tables:
        LlmUsageLog.__table__.create(bind=eng, checkfirst=True)
        report['llm_usage_logs_table_created'] = True
    else:
        existing_indexes = {
            idx.get('name')
            for idx in insp.get_indexes('llm_usage_logs')
            if idx.get('name')
        }
        for idx in LlmUsageLog.__table__.indexes:
            if idx.name and idx.name not in existing_indexes:
                idx.create(bind=eng, checkfirst=True)

    return report


def main() -> int:
    result = migrate()
    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
