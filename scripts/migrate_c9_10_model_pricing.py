# -*- coding: utf-8 -*-
"""C9.10 幂等数据库迁移脚本（兼容 SQLite 与 PostgreSQL 16）。

变更内容：
1. user_model_configs 幂等新增 4 个可空单价列（Numeric(14, 6)，单位：元 / 百万 Tokens）：
   flash_prompt_price_per_m / flash_completion_price_per_m /
   flagship_prompt_price_per_m / flagship_completion_price_per_m；
2. 幂等创建全局模型参考单价表 model_pricing_configs 及 model_name_cf 唯一索引。
本模块严禁 print() 输出。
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
from backend.models import ModelPricingConfig

_USER_PRICE_COLS = (
    'flash_prompt_price_per_m',
    'flash_completion_price_per_m',
    'flagship_prompt_price_per_m',
    'flagship_completion_price_per_m',
)


def migrate(engine=None) -> dict:
    owns_engine = False
    if isinstance(engine, str):
        eng = create_engine(engine)
        owns_engine = True
    else:
        eng = engine or get_engine()

    report = {
        'dialect': eng.dialect.name,
        'user_model_configs_added_columns': [],
        'model_pricing_configs_table_created': False,
    }
    try:
        insp = inspect(eng)
        tables = set(insp.get_table_names())

        if 'user_model_configs' in tables:
            existing_cols = {
                str(c.get('name') or '').strip()
                for c in insp.get_columns('user_model_configs')
            }
            col_type = 'NUMERIC(14, 6)'
            missing = [c for c in _USER_PRICE_COLS if c not in existing_cols]
            if missing:
                with eng.begin() as conn:
                    for col_name in missing:
                        conn.execute(
                            text(f'ALTER TABLE user_model_configs ADD COLUMN {col_name} {col_type} NULL')
                        )
                        report['user_model_configs_added_columns'].append(col_name)

        if 'model_pricing_configs' not in tables:
            ModelPricingConfig.__table__.create(bind=eng, checkfirst=True)
            report['model_pricing_configs_table_created'] = True
        else:
            existing_idx = {
                idx.get('name')
                for idx in insp.get_indexes('model_pricing_configs')
                if idx.get('name')
            }
            for idx in ModelPricingConfig.__table__.indexes:
                if idx.name and idx.name not in existing_idx:
                    idx.create(bind=eng, checkfirst=True)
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
