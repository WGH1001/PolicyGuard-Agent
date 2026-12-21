# -*- coding: utf-8 -*-
"""C9.12 幂等数据库迁移脚本（兼容 SQLite 与 PostgreSQL 16）。

变更内容：
1. 幂等创建 qa_sessions 表及索引；
2. 幂等为 qa_records、qa_attachments 新增可空列 session_id 及索引（PG16 可选补建外键约束）；
3. 存量无损回填：按 (tenant_id, policy_id) 为历史 session_id IS NULL 的 qa_records 归并/创建 qa_sessions 并回填 session_id；
4. 附件回填：已绑定记录的 qa_attachments 继承对应 qa_records.session_id，未绑定托盘附件回填至同 (tenant_id, policy_id) 最新会话。
本模块严禁向标准输出打印调试信息。
"""
from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
import sys
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from backend.database import get_engine
from backend.models import Policy, QaAttachment, QaRecord, QaSession, _utc_now

_GLOBAL_SESSION_TITLE = '全库综合政策问答'


def _ensure_pg_fk(conn, table_name: str, constraint_name: str) -> None:
    exists = conn.execute(
        text(
            "SELECT 1 FROM pg_constraint WHERE conname = :cname LIMIT 1"
        ),
        {'cname': constraint_name},
    ).scalar()
    if not exists:
        conn.execute(
            text(
                f'ALTER TABLE {table_name} ADD CONSTRAINT {constraint_name} '
                'FOREIGN KEY (session_id) REFERENCES qa_sessions(id) ON DELETE SET NULL'
            )
        )


def _ensure_session_id_column(eng, insp, table_name: str, idx_name: str, fk_name: str) -> bool:
    existing_cols = {
        str(c.get('name') or '').strip()
        for c in insp.get_columns(table_name)
    }
    added = False
    with eng.begin() as conn:
        if 'session_id' not in existing_cols:
            conn.execute(text(f'ALTER TABLE {table_name} ADD COLUMN session_id INTEGER NULL'))
            added = True
        conn.execute(text(f'CREATE INDEX IF NOT EXISTS {idx_name} ON {table_name} (session_id)'))
        if eng.dialect.name == 'postgresql':
            _ensure_pg_fk(conn, table_name, fk_name)
    return added


def _backfill_legacy_records_and_attachments(eng) -> tuple[int, int, int]:
    sessions_created = 0
    records_backfilled = 0
    attachments_backfilled = 0

    with Session(bind=eng) as session:
        # 1) 扫描 session_id IS NULL 的存量问答记录，按 (tenant_id, policy_id) 分组回填
        legacy_records = (
            session.query(QaRecord)
            .filter(QaRecord.session_id.is_(None))
            .order_by(QaRecord.id.asc())
            .all()
        )
        if legacy_records:
            grouped: dict[tuple[int, Optional[str]], list[QaRecord]] = defaultdict(list)
            for rec in legacy_records:
                grouped[(int(rec.tenant_id), rec.policy_id)].append(rec)

            pids = list({pid for _, pid in grouped.keys() if pid})
            policy_titles = (
                dict(session.query(Policy.policy_id, Policy.title).filter(Policy.policy_id.in_(pids)).all())
                if pids else {}
            )

            for (tid, pid), recs in grouped.items():
                sess_q = session.query(QaSession).filter(QaSession.tenant_id == tid)
                if pid is not None:
                    sess_q = sess_q.filter(QaSession.policy_id == pid)
                else:
                    sess_q = sess_q.filter(QaSession.policy_id.is_(None))
                sess = sess_q.order_by(QaSession.updated_at.desc(), QaSession.id.desc()).first()
                if sess is None:
                    title = _GLOBAL_SESSION_TITLE if pid is None else (policy_titles.get(pid) or '指定政策问答')[:160]
                    created_times = [r.created_at for r in recs if r.created_at is not None]
                    min_ts = min(created_times) if created_times else _utc_now()
                    max_ts = max(created_times) if created_times else min_ts
                    first_creator = next((r.created_by for r in recs if r.created_by), 'user')
                    sess = QaSession(
                        tenant_id=tid,
                        policy_id=pid,
                        title=title,
                        is_pinned=False,
                        pinned_at=None,
                        created_by=first_creator,
                        created_at=min_ts,
                        updated_at=max_ts,
                    )
                    session.add(sess)
                    session.flush()
                    sessions_created += 1

                for rec in recs:
                    rec.session_id = int(sess.id)
                    records_backfilled += 1

        # 2) 回填 session_id IS NULL 的附件
        legacy_atts = (
            session.query(QaAttachment)
            .filter(QaAttachment.session_id.is_(None))
            .order_by(QaAttachment.id.asc())
            .all()
        )
        if legacy_atts:
            bound_rec_ids = list({int(a.record_id) for a in legacy_atts if a.record_id is not None})
            rec_sess_map = (
                dict(
                    session.query(QaRecord.id, QaRecord.session_id)
                    .filter(QaRecord.id.in_(bound_rec_ids))
                    .all()
                )
                if bound_rec_ids else {}
            )
            latest_cache: dict[tuple[int, Optional[str]], Optional[int]] = {}
            for att in legacy_atts:
                target_sid: Optional[int] = None
                if att.record_id is not None:
                    target_sid = rec_sess_map.get(int(att.record_id))
                else:
                    key = (int(att.tenant_id), att.policy_id)
                    if key not in latest_cache:
                        sq = session.query(QaSession.id).filter(QaSession.tenant_id == key[0])
                        if key[1] is not None:
                            sq = sq.filter(QaSession.policy_id == key[1])
                        else:
                            sq = sq.filter(QaSession.policy_id.is_(None))
                        row = sq.order_by(QaSession.updated_at.desc(), QaSession.id.desc()).first()
                        latest_cache[key] = int(row[0]) if row is not None else None
                    target_sid = latest_cache[key]

                if target_sid is not None:
                    att.session_id = int(target_sid)
                    attachments_backfilled += 1

        session.commit()

    return sessions_created, records_backfilled, attachments_backfilled


def migrate(engine=None) -> dict:
    owns_engine = False
    if isinstance(engine, str):
        eng = create_engine(engine)
        owns_engine = True
    else:
        eng = engine or get_engine()

    report = {
        'ok': True,
        'dialect': eng.dialect.name,
        'qa_sessions_table_created': False,
        'qa_sessions_indexes_added': [],
        'qa_records_session_id_added': False,
        'qa_attachments_session_id_added': False,
        'sessions_created_for_backfill': 0,
        'records_backfilled': 0,
        'attachments_backfilled': 0,
    }
    try:
        insp = inspect(eng)
        tables = set(insp.get_table_names())

        if 'qa_sessions' not in tables:
            QaSession.__table__.create(bind=eng, checkfirst=True)
            report['qa_sessions_table_created'] = True
        else:
            existing_idx = {
                idx.get('name')
                for idx in insp.get_indexes('qa_sessions')
                if idx.get('name')
            }
            for idx in QaSession.__table__.indexes:
                if idx.name and idx.name not in existing_idx:
                    idx.create(bind=eng, checkfirst=True)
                    report['qa_sessions_indexes_added'].append(idx.name)

        if 'qa_records' in tables:
            report['qa_records_session_id_added'] = _ensure_session_id_column(
                eng,
                insp,
                'qa_records',
                'ix_qa_records_session_id',
                'fk_qa_records_session_id',
            )

        if 'qa_attachments' in tables:
            report['qa_attachments_session_id_added'] = _ensure_session_id_column(
                eng,
                insp,
                'qa_attachments',
                'ix_qa_attachments_session_id',
                'fk_qa_attachments_session_id',
            )

        if 'qa_records' in tables and 'qa_attachments' in tables:
            s_cnt, r_cnt, a_cnt = _backfill_legacy_records_and_attachments(eng)
            report['sessions_created_for_backfill'] = s_cnt
            report['records_backfilled'] = r_cnt
            report['attachments_backfilled'] = a_cnt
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
