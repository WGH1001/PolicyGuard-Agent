# -*- coding: utf-8 -*-
"""C9 · 生产环境一键全量幂等初始化脚本（兼容 SQLite 与 PostgreSQL 16）。

执行顺序：
1. init_db(engine) 建表 + 演示租户/三角色初始账号；
2. 串联全部 15 份迁移脚本（C2 → C3 → C5 → C6 → C7 → C8.5a → C8.5b → C9.5 → C9.6a → C9.9 → C9.10 → C9.11 → C9.12 → C9.13 → C9.17）；
3. 若数据包目录存在且未传 --skip-import，校验并幂等导入基线与北京增量政策包；
4. 若 SEED_DEMO_DATA=1，幂等补种演示企业「北京双湃智安」与非抢占式科研团队「北京交通大学工业互联网安全研究中心」；
5. 输出无明文口令/密钥的结构化 JSON 报告。
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import func

from backend.database import SEED_TENANT, get_engine, get_session_factory, init_db
from backend.models import (
    Enterprise,
    Policy,
    PolicyClause,
    PolicyCondition,
    PolicyFile,
    PolicySource,
    Tenant,
)
from backend.services.enterprise import ensure_demo_enterprise, ensure_demo_research_team
from scripts import (
    import_beijing_2027,
    import_pi_export,
    migrate_c2_enterprise,
    migrate_c3_sources,
    migrate_c5_interpretation,
    migrate_c6_qa,
    migrate_c7_watchlist,
    migrate_c8_5a_security_logs_branding,
    migrate_c8_5b_notify_dict_search,
    migrate_c9_5_llm_usage,
    migrate_c9_6_discovery,
    migrate_c9_9_regions,
    migrate_c9_10_model_pricing,
    migrate_c9_11_qa_attachments,
    migrate_c9_12_qa_sessions,
    migrate_c9_13_react_qa,
    migrate_c9_17_research_team,
)

DEFAULT_PI_DIR = ROOT / 'data' / 'migration' / 'pi_export_20261211'
DEFAULT_BJ27_DIR = ROOT / 'data' / 'migration' / 'beijing_2027_batch'
_TRUTHY = frozenset({'1', 'true', 'yes', 'on'})


def _ensure_storage_dirs() -> None:
    for env_key in ('PI_DATA_ROOT', 'PI_STORAGE_ROOT'):
        raw = os.environ.get(env_key, '').strip()
        if raw:
            try:
                Path(raw).mkdir(parents=True, exist_ok=True)
            except OSError:
                pass


def run_init_prod(
    *,
    engine=None,
    database_url: Optional[str] = None,
    skip_import: bool = False,
    pi_dir: Optional[Path] = None,
    bj27_dir: Optional[Path] = None,
) -> dict[str, Any]:
    _ensure_storage_dirs()
    eng = engine or get_engine(database_url)
    eff_url = database_url or eng.url.render_as_string(hide_password=False)

    init_db(eng)

    migrations = {
        'c2_enterprise': migrate_c2_enterprise.migrate_c2_enterprise(engine=eng),
        'c3_sources': migrate_c3_sources.migrate(database_url=eff_url),
        'c5_interpretation': migrate_c5_interpretation.migrate(database_url=eff_url),
        'c6_qa': migrate_c6_qa.migrate(database_url=eff_url),
        'c7_watchlist': migrate_c7_watchlist.migrate(database_url=eff_url),
        'c8_5a_security_logs_branding': migrate_c8_5a_security_logs_branding.migrate(engine=eng),
        'c8_5b_notify_dict_search': migrate_c8_5b_notify_dict_search.migrate(engine=eng),
        'c9_5_llm_usage': migrate_c9_5_llm_usage.migrate(engine=eng),
        'c9_6_discovery': migrate_c9_6_discovery.migrate(engine=eng),
        'c9_9_regions': migrate_c9_9_regions.migrate(engine=eng),
        'c9_10_model_pricing': migrate_c9_10_model_pricing.migrate(engine=eng),
        'c9_11_qa_attachments': migrate_c9_11_qa_attachments.migrate(engine=eng),
        'c9_12_qa_sessions': migrate_c9_12_qa_sessions.migrate(engine=eng),
        'c9_13_react_qa': migrate_c9_13_react_qa.migrate(engine=eng),
        'c9_17_research_team': migrate_c9_17_research_team.migrate(engine=eng),
    }

    session_factory = get_session_factory(eng)
    imports: dict[str, Any] = {'skipped': bool(skip_import)}
    if not skip_import:
        pi_path = Path(pi_dir) if pi_dir is not None else DEFAULT_PI_DIR
        if (pi_path / 'VERIFY.json').is_file():
            verify_pi = import_pi_export.verify_package(pi_path)
            if not verify_pi.get('ok', False):
                raise RuntimeError(f'基线政策包校验失败：{verify_pi.get("errors")}')
            pkg_pi = import_pi_export.load_package(pi_path)
            with session_factory() as session:
                imports['pi_export_20261211'] = import_pi_export.import_package(session, pkg_pi)
                session.commit()
        else:
            imports['pi_export_20261211'] = {'status': 'not_found'}

        bj_path = Path(bj27_dir) if bj27_dir is not None else DEFAULT_BJ27_DIR
        if (bj_path / 'VERIFY.json').is_file():
            verify_bj = import_beijing_2027.verify_package(bj_path)
            if not verify_bj.get('ok', False):
                raise RuntimeError(f'北京增量政策包校验失败：{verify_bj.get("errors")}')
            pkg_bj = import_beijing_2027.load_package(bj_path)
            with session_factory() as session:
                imports['beijing_2027_batch'] = import_beijing_2027.import_package(session, pkg_bj)
                session.commit()
        else:
            imports['beijing_2027_batch'] = {'status': 'not_found'}

    seed_enabled = os.environ.get('SEED_DEMO_DATA', '0').strip().lower() in _TRUTHY
    demo_seed: dict[str, Any]
    demo_research_seed: dict[str, Any]
    with session_factory() as session:
        if seed_enabled:
            tenant = session.query(Tenant).filter_by(code=SEED_TENANT['code']).first()
            tid = int(tenant.id) if tenant is not None else None
            demo_seed = ensure_demo_enterprise(session, tenant_id=tid)
            demo_research_seed = ensure_demo_research_team(session, tenant_id=tid)
            session.commit()
        else:
            demo_seed = {'skipped': True, 'reason': 'SEED_DEMO_DATA!=1'}
            demo_research_seed = {'skipped': True, 'reason': 'SEED_DEMO_DATA!=1'}

        counts = {
            'policies': int(session.query(func.count(Policy.policy_id)).scalar() or 0),
            'policy_files': int(session.query(func.count(PolicyFile.file_id)).scalar() or 0),
            'policy_clauses': int(session.query(func.count(PolicyClause.clause_id)).scalar() or 0),
            'policy_sources': int(session.query(func.count(PolicySource.source_id)).scalar() or 0),
            'policy_conditions': int(session.query(func.count(PolicyCondition.gold_id)).scalar() or 0),
            'enterprises': int(session.query(func.count(Enterprise.id)).scalar() or 0),
        }

    return {
        'ok': True,
        'dialect': eng.dialect.name,
        'migrations': migrations,
        'imports': imports,
        'demo_seed': demo_seed,
        'demo_research_seed': demo_research_seed,
        'counts': counts,
        'reminders': [
            '请首次登录后立即修改三角色初始密码；',
            '可按需在「系统设置 → 品牌与安全」开启强密码字符组合要求；',
            '若需启用 LLM 解读与问答，请配置 PRIVATE_API_KEY 并 force-recreate app。',
        ],
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description='策衡生产环境一键幂等初始化')
    parser.add_argument('--skip-import', action='store_true', help='跳过政策数据包导入')
    parser.add_argument('--pi-dir', type=str, default=None, help='基线政策数据包目录')
    parser.add_argument('--bj27-dir', type=str, default=None, help='北京增量政策数据包目录')
    parser.add_argument('--database-url', type=str, default=None, help='显式指定数据库连接串')
    args = parser.parse_args(argv)

    result = run_init_prod(
        database_url=args.database_url,
        skip_import=args.skip_import,
        pi_dir=(Path(args.pi_dir) if args.pi_dir else None),
        bj27_dir=(Path(args.bj27_dir) if args.bj27_dir else None),
    )
    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
