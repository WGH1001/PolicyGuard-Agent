# -*- coding: utf-8 -*-
"""C9.6a 幂等数据库迁移脚本（兼容 SQLite 与 PostgreSQL 16）。

变更内容：
1. 新建 policy_discovery_runs 表及索引；
2. 新建 policy_discovery_candidates 表及索引；
3. 按 source_id 存在即跳过策略，幂等补齐 config/discovery_channels.yaml 官方栏目来源至 policy_sources。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, inspect

from backend.database import get_engine, get_session_factory
from backend.models import PolicyDiscoveryCandidate, PolicyDiscoveryRun
from backend.services.policy_discovery import sync_discovery_channel_sources


def migrate(engine=None) -> dict:
    owns_engine = False
    if isinstance(engine, str):
        eng = create_engine(engine)
        owns_engine = True
    else:
        eng = engine or get_engine()
    report = {
        'dialect': eng.dialect.name,
        'policy_discovery_runs_table_created': False,
        'policy_discovery_candidates_table_created': False,
        'channel_sources_created': 0,
        'channel_sources_skipped': 0,
    }

    try:
        insp = inspect(eng)
        tables = set(insp.get_table_names())

        if 'policy_discovery_runs' not in tables:
            PolicyDiscoveryRun.__table__.create(bind=eng, checkfirst=True)
            report['policy_discovery_runs_table_created'] = True
        else:
            existing_idx = {
                idx.get('name')
                for idx in insp.get_indexes('policy_discovery_runs')
                if idx.get('name')
            }
            for idx in PolicyDiscoveryRun.__table__.indexes:
                if idx.name and idx.name not in existing_idx:
                    idx.create(bind=eng, checkfirst=True)

        if 'policy_discovery_candidates' not in tables:
            PolicyDiscoveryCandidate.__table__.create(bind=eng, checkfirst=True)
            report['policy_discovery_candidates_table_created'] = True
        else:
            existing_idx = {
                idx.get('name')
                for idx in insp.get_indexes('policy_discovery_candidates')
                if idx.get('name')
            }
            for idx in PolicyDiscoveryCandidate.__table__.indexes:
                if idx.name and idx.name not in existing_idx:
                    idx.create(bind=eng, checkfirst=True)

        insp = inspect(eng)
        if 'policy_sources' in set(insp.get_table_names()):
            sf = get_session_factory(eng)
            with sf() as session:
                sync_res = sync_discovery_channel_sources(session)
                session.commit()
                report['channel_sources_created'] = sync_res['created']
                report['channel_sources_skipped'] = sync_res['skipped']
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
