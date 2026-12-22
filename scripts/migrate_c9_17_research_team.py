# -*- coding: utf-8 -*-
"""C9.17 高校科研团队双主体视角幂等数据库迁移脚本（兼容 SQLite 与 PostgreSQL 16）。

变更内容：
1. enterprises 幂等补齐 subject_type（VARCHAR(32) NOT NULL DEFAULT 'enterprise'）及索引 ix_enterprises_subject_type；
2. enterprise_profiles 幂等补齐可空 JSON 列 research_meta；
3. policies 幂等补齐可空 JSON 列 eligible_subjects；
4. 仅对 eligible_subjects IS NULL 的存量政策调用 core/matching.py::infer_eligible_subjects 确定性回填（已标注政策绝不覆写）。
本模块严禁向标准输出打印调试信息。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, inspect, text

from backend.database import get_engine, get_session_factory
from backend.models import Policy
from core.matching import infer_eligible_subjects


def migrate(engine=None) -> dict[str, Any]:
    owns_engine = False
    if isinstance(engine, str):
        eng = create_engine(engine)
        owns_engine = True
    else:
        eng = engine or get_engine()

    report: dict[str, Any] = {
        'ok': True,
        'dialect': eng.dialect.name,
        'enterprises_subject_type_added': False,
        'enterprises_subject_type_index_added': False,
        'profiles_research_meta_added': False,
        'policies_eligible_subjects_added': False,
        'policies_backfilled': 0,
    }
    try:
        insp = inspect(eng)
        tables = set(insp.get_table_names())
        ent_cols = (
            {str(c.get('name') or '').strip() for c in insp.get_columns('enterprises')}
            if 'enterprises' in tables
            else set()
        )
        ent_idxs = (
            {str(ix.get('name') or '').strip() for ix in insp.get_indexes('enterprises')}
            if 'enterprises' in tables
            else set()
        )
        prof_cols = (
            {str(c.get('name') or '').strip() for c in insp.get_columns('enterprise_profiles')}
            if 'enterprise_profiles' in tables
            else set()
        )
        pol_cols = (
            {str(c.get('name') or '').strip() for c in insp.get_columns('policies')}
            if 'policies' in tables
            else set()
        )

        with eng.begin() as conn:
            if 'enterprises' in tables:
                if 'subject_type' not in ent_cols:
                    conn.execute(
                        text("ALTER TABLE enterprises ADD COLUMN subject_type VARCHAR(32) NOT NULL DEFAULT 'enterprise'")
                    )
                    report['enterprises_subject_type_added'] = True
                if 'ix_enterprises_subject_type' not in ent_idxs:
                    conn.execute(
                        text('CREATE INDEX IF NOT EXISTS ix_enterprises_subject_type ON enterprises (subject_type)')
                    )
                    report['enterprises_subject_type_index_added'] = True

            if 'enterprise_profiles' in tables:
                if 'research_meta' not in prof_cols:
                    conn.execute(text('ALTER TABLE enterprise_profiles ADD COLUMN research_meta JSON NULL'))
                    report['profiles_research_meta_added'] = True

            if 'policies' in tables:
                if 'eligible_subjects' not in pol_cols:
                    conn.execute(text('ALTER TABLE policies ADD COLUMN eligible_subjects JSON NULL'))
                    report['policies_eligible_subjects_added'] = True

        if 'policies' in tables:
            sf = get_session_factory(eng)
            with sf() as session:
                all_rows = session.query(Policy).all()
                backfilled = 0
                for pol in all_rows:
                    if pol.eligible_subjects is not None:
                        continue
                    pol.eligible_subjects = infer_eligible_subjects(
                        pol.title,
                        pol.issuer,
                        pol.raw_text,
                        pol.policy_type,
                    )
                    backfilled += 1
                if backfilled:
                    session.commit()
                report['policies_backfilled'] = backfilled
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
