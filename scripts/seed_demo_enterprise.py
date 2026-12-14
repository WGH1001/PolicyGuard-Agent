# -*- coding: utf-8 -*-
"""C2 演示企业「北京双湃智安」幂等种子脚本。

约束：
- SEED_DEMO_DATA=0/false/no/off 时立即退出 0，不连接数据库、不写任何行；
- 仅向 tenant.code == 'policyguard' 写入，租户不存在时退出 1 并提示先运行 init_db()；
- 幂等键为 (tenant_id, name)；仅当本租户尚无激活企业时将双湃设为激活，不抢占用户选择。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.database import get_engine, get_session_factory
from backend.services.enterprise import ensure_demo_enterprise, is_seed_demo_enabled


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='幂等写入「北京双湃智安」演示企业与画像')
    parser.add_argument('--database-url', default=None, help='可选数据库连接串')
    args = parser.parse_args(argv)

    if not is_seed_demo_enabled():
        print('SEED_DEMO_DATA 已关闭，跳过双湃演示企业写入。')
        return 0

    engine = get_engine(args.database_url)
    SessionLocal = get_session_factory(engine)
    with SessionLocal() as session:
        try:
            result = ensure_demo_enterprise(session)
            session.commit()
        except RuntimeError as exc:
            session.rollback()
            print(str(exc), file=sys.stderr)
            return 1

    print(
        f"双湃演示种子执行完成: created={result.get('created')}, "
        f"enterprise_id={result.get('enterprise_id')}, is_active={result.get('is_active')}"
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
