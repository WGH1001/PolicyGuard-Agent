# -*- coding: utf-8 -*-
"""C8.5a 幂等数据库迁移脚本（兼容 SQLite 与 PostgreSQL 16）。

变更内容：
1. 新建 platform_settings 表并幂等插入 id=1 默认行；
2. 新建 http_traffic_logs 表及 4 个查询索引；
3. audit_logs 表幂等新增 category VARCHAR(32) 列及索引 ix_audit_logs_category；
4. 按确定性分类规则回填历史 category IS NULL 的审计记录（二次执行零改动）。
"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import inspect, text

from backend.auth import classify_audit_category
from backend.database import get_engine, get_session_factory
from backend.models import AuditLog, HttpTrafficLog, PlatformSetting


def migrate(engine=None) -> dict:
    eng = engine or get_engine()
    report = {
        'dialect': eng.dialect.name,
        'platform_settings_table_created': False,
        'platform_settings_row_seeded': False,
        'http_traffic_logs_table_created': False,
        'audit_logs_category_added': False,
        'audit_logs_category_index_added': False,
        'audit_logs_backfilled': 0,
    }

    insp = inspect(eng)
    tables = set(insp.get_table_names())

    if 'platform_settings' not in tables:
        PlatformSetting.__table__.create(bind=eng, checkfirst=True)
        report['platform_settings_table_created'] = True

    if 'http_traffic_logs' not in tables:
        HttpTrafficLog.__table__.create(bind=eng, checkfirst=True)
        report['http_traffic_logs_table_created'] = True

    insp = inspect(eng)
    audit_cols = {col['name'] for col in insp.get_columns('audit_logs')}
    with eng.begin() as conn:
        if 'category' not in audit_cols:
            if eng.dialect.name == 'postgresql':
                conn.execute(text('ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS category VARCHAR(32)'))
            else:
                conn.execute(text('ALTER TABLE audit_logs ADD COLUMN category VARCHAR(32)'))
            report['audit_logs_category_added'] = True

        insp_idx = inspect(conn)
        existing_indexes = {idx['name'] for idx in insp_idx.get_indexes('audit_logs')}
        if 'ix_audit_logs_category' not in existing_indexes:
            conn.execute(text('CREATE INDEX IF NOT EXISTS ix_audit_logs_category ON audit_logs (category)'))
            report['audit_logs_category_index_added'] = True

    session_factory = get_session_factory(eng)
    with session_factory() as session:
        default_row = session.query(PlatformSetting).filter_by(id=1).first()
        if default_row is None:
            session.add(PlatformSetting(
                id=1,
                brand_title='策衡',
                brand_subtitle='企业政策资质预审',
                brand_logo_preset='shield',
                brand_logo_data_url=None,
                brand_theme='light',
                password_min_length=8,
                password_require_upper=False,
                password_require_lower=False,
                password_require_digit=False,
                password_require_special=False,
                login_captcha_required=None,
                login_agreement_required=None,
                updated_by='migration',
                updated_at=datetime.now(),
            ))
            report['platform_settings_row_seeded'] = True

        null_rows = session.query(AuditLog).filter(AuditLog.category.is_(None)).all()
        for row in null_rows:
            row.category = classify_audit_category(row.action, row.target)
            report['audit_logs_backfilled'] += 1

        session.commit()

    return report


def main() -> int:
    result = migrate()
    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
