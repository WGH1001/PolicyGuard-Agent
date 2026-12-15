# -*- coding: utf-8 -*-
"""C7 · 关注台账、五态状态机、只追加历史、变更追踪与条款级 diff 离线测试。"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from backend import models as m
from core.clause_diff import compute_clause_diff
from scripts.migrate_c7_watchlist import migrate as migrate_c7


def _seed_c7_world(client, session_factory, admin_token, auth_headers):
    with session_factory() as s:
        s.merge(m.Region(region_code='000000', region_name='全国', level='national'))
        s.merge(m.Region(region_code='110000', region_name='北京市', parent_code='000000', level='provincial'))
        s.merge(m.Industry(industry_code='I', industry_name='信息传输', is_selectable=False))
        s.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', parent_code='I', is_selectable=True))
        s.flush()

        # 现行无变更政策（含 deadline 但无 application_windows，用于验证合并优先级）
        s.merge(m.Policy(
            policy_id='POL-WL-ACTIVE', title='北京市软件产业研发资助政策', issuer='市经信局',
            document_no='京经信发〔2026〕1号', policy_type='财政补贴',
            region_code='110000', region_name='北京市', status='active',
            deadline=date(2026, 10, 31),
            source_url='https://www.beijing.gov.cn/wl-active',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text='第一条 支持软件企业开展核心技术攻关。', raw_text_available=True,
        ))
        # 现行无变更无窗口政策（用于完整五态流转）
        s.merge(m.Policy(
            policy_id='POL-WL-FLOW', title='北京市网络安全技术创新指引', issuer='市科委',
            document_no='京科发〔2026〕2号', policy_type='研发创新',
            region_code='110000', region_name='北京市', status='active',
            source_url='https://www.beijing.gov.cn/wl-flow',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text='第一条 鼓励企业提升安全能力。', raw_text_available=True,
        ))
        # 已失效政策（模拟实库 POL-BJ27-020 / closed）
        s.merge(m.Policy(
            policy_id='POL-WL-CLOSED', title='2025年人工智能算力券申报通知（已关闭）', issuer='市经信局',
            document_no='京经信发〔2025〕9号', policy_type='财政补贴',
            region_code='110000', region_name='北京市', status='closed',
            deadline=date(2025, 12, 31),
            source_url='https://www.beijing.gov.cn/wl-closed',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text='第一条 算力券补贴最高200万元。', raw_text_available=True,
        ))
        # 双版本政策（用于 revision_of / supersedes 变更检测与条款级 diff）
        s.merge(m.Policy(
            policy_id='POL-DIFF-OLD', title='高新技术企业认定管理办法（旧版）', issuer='科技部',
            document_no='国科发火〔2016〕32号', policy_type='资质认定',
            region_code='000000', region_name='全国', status='superseded',
            published_at=date(2016, 1, 29),
            source_url='https://www.gov.cn/hitech-old',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text='旧版原文。', raw_text_available=True,
        ))
        s.merge(m.Policy(
            policy_id='POL-DIFF-NEW', title='高新技术企业认定管理办法（修订版）', issuer='科技部',
            document_no='国科发火〔2026〕88号', policy_type='资质认定',
            region_code='000000', region_name='全国', status='active',
            published_at=date(2026, 3, 1),
            revision_of='POL-DIFF-OLD', supersedes='POL-DIFF-OLD',
            source_url='https://www.gov.cn/hitech-new',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text='新版原文。', raw_text_available=True,
        ))
        s.flush()

        for pid, rows in [
            ('POL-DIFF-OLD', [
                ('F-OLD', 'CL-OLD-1', 1, '第一条', '本办法适用于境内注册成立一年以上的居民企业。'),
                ('F-OLD', 'CL-OLD-2', 2, '第二条', '高新技术企业研发费用占比不低于3%。'),
                ('F-OLD', 'CL-OLD-3', 3, '第三条', '旧版独有的纸质申报材料装订条款。'),
            ]),
            ('POL-DIFF-NEW', [
                ('F-NEW', 'CL-NEW-1', 1, '第一条', '本办法适用于境内注册成立一年以上的居民企业。'),
                ('F-NEW', 'CL-NEW-2', 2, '第二条', '高新技术企业研发费用占比不低于5%，鼓励人工智能投入。'),
                ('F-NEW', 'CL-NEW-4', 3, '第三条', '新版新增全流程线上无纸化申报通道条款。'),
            ]),
        ]:
            fid = rows[0][0]
            full_text = '\n'.join(r[4] for r in rows)
            s.merge(m.PolicyFile(
                file_id=fid, policy_id=pid, role='body',
                storage_key=f'policies/{pid}.txt', sha256='a' * 64,
                extracted_sha256='a' * 64, extracted_text=full_text,
                parse_status='parsed',
            ))
            s.flush()
            cursor = 0
            for _, cid, seq, cno, txt in rows:
                s.merge(m.PolicyClause(
                    clause_id=cid, policy_id=pid, file_id=fid, seq=seq, clause_no=cno,
                    char_start=cursor, char_end=cursor + len(txt), text=txt, source_sha256='a' * 64,
                ))
                cursor += len(txt) + 1
        s.commit()

    ah = auth_headers(admin_token)
    ent = client.post('/api/enterprises', json={'name': '北京双湃智安'}, headers=ah).json()
    client.post(f"/api/enterprises/{ent['id']}/activate", headers=ah)
    client.post(
        f"/api/enterprises/{ent['id']}/profile/confirm",
        json={
            'region_code': '110000', 'industry_code': 'I65', 'scale': '中小企业',
            'keywords': ['网络安全'], 'qualifications': ['高新技术企业'],
        },
        headers=ah,
    )
    return ah, ent['id']


def test_migrate_c7_sqlite_idempotent_and_normalizes_watching(tmp_path: Path) -> None:
    db_file = tmp_path / 'legacy_c7.db'
    db_url = f'sqlite:///{db_file.as_posix()}'
    eng = create_engine(db_url)
    with eng.begin() as conn:
        conn.execute(text(
            'CREATE TABLE watchlist_items ('
            'id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL, '
            'enterprise_id INTEGER NOT NULL, policy_id VARCHAR(64) NOT NULL, '
            "status VARCHAR(32) NOT NULL DEFAULT 'watching', owner VARCHAR(64), "
            'note TEXT, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)'
        ))
        conn.execute(text(
            'CREATE TABLE calendar_obligations ('
            'id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL, '
            'enterprise_id INTEGER NOT NULL, policy_id VARCHAR(64) NOT NULL, '
            'window_id VARCHAR(64), due_at DATE, remind_at DATE, '
            "status VARCHAR(32) NOT NULL DEFAULT 'pending', note TEXT, created_at DATETIME NOT NULL)"
        ))
        conn.execute(text(
            "INSERT INTO watchlist_items (tenant_id, enterprise_id, policy_id, status, created_at, updated_at) "
            "VALUES (1, 1, 'P1', 'watching', '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
        ))
        conn.execute(text(
            "INSERT INTO calendar_obligations (tenant_id, enterprise_id, policy_id, created_at) "
            "VALUES (1, 1, 'P1', '2026-01-02 00:00:00')"
        ))
    eng.dispose()

    first = migrate_c7(db_url)
    assert first['normalized_watching'] == 1
    assert 'watchlist_items.target_deadline' in first['added_columns']
    assert 'calendar_obligations.obligation_type' in first['added_columns']
    assert 'uq_calendar_no_win_tenant_ent_pol_type' in first['added_indexes']

    second = migrate_c7(db_url)
    assert second['added_columns'] == []
    assert second['added_indexes'] == []
    assert second['normalized_watching'] == 0

    eng2 = create_engine(db_url)
    with eng2.connect() as conn:
        assert conn.execute(text('SELECT status FROM watchlist_items')).scalar() == 'evaluating'
        assert conn.execute(text('SELECT updated_at FROM calendar_obligations')).scalar() is not None
    eng2.dispose()


def test_watchlist_fsm_history_delete_sync_and_isolation(
    client, session_factory, admin_token, auth_headers,
) -> None:
    ah, ent_id = _seed_c7_world(client, session_factory, admin_token, auth_headers)

    # 无政策 -> 404；注入 tenant_id -> 422
    assert client.post('/api/watchlist', json={'policy_id': 'POL-NOPE'}, headers=ah).status_code == 404
    assert client.post('/api/watchlist', json={'policy_id': 'POL-WL-FLOW', 'tenant_id': 99}, headers=ah).status_code == 422
    assert client.get('/api/watchlist/changes?tenant_id=2', headers=ah).status_code == 422

    # 1) 认领现行政策 POL-WL-ACTIVE（无窗口，policy.deadline=2026-10-31，target_deadline=2026-09-15）
    c_act = client.post(
        '/api/watchlist',
        json={'policy_id': 'POL-WL-ACTIVE', 'owner': '张三', 'target_deadline': '2026-09-15', 'note': '优先跟进'},
        headers=ah,
    )
    assert c_act.status_code == 201
    act = c_act.json()
    assert act['status'] == 'evaluating'
    assert act['is_expired'] is False
    assert act['policy_inactive'] is False
    assert act['has_change'] is False

    # 重复认领 -> 409 watchlist_already_exists
    dup = client.post('/api/watchlist', json={'policy_id': 'POL-WL-ACTIVE'}, headers=ah)
    assert dup.status_code == 409
    assert dup.json()['detail']['code'] == 'watchlist_already_exists'

    # 验证单条联动同步日历 & 合并优先级 target_deadline > policy.deadline
    cal = client.get('/api/calendar?as_of=2026-09-01', headers=ah).json()
    act_obs = [o for o in cal['items'] if o['policy_id'] == 'POL-WL-ACTIVE']
    assert len(act_obs) == 1
    assert act_obs[0]['window_id'] is None
    assert act_obs[0]['due_at'] == '2026-09-15'

    # 改期 target_deadline -> 同事务更新同一条无窗口日历记录
    upd_dl = client.patch(f"/api/watchlist/{act['id']}", json={'target_deadline': '2026-09-20'}, headers=ah)
    assert upd_dl.status_code == 200
    cal2 = client.get('/api/calendar?as_of=2026-09-01', headers=ah).json()
    act_obs2 = [o for o in cal2['items'] if o['policy_id'] == 'POL-WL-ACTIVE']
    assert len(act_obs2) == 1
    assert act_obs2[0]['due_at'] == '2026-09-20'

    # 清空 target_deadline -> 回退至 policy.deadline（2026-10-31）
    clr_dl = client.patch(f"/api/watchlist/{act['id']}", json={'target_deadline': None}, headers=ah)
    assert clr_dl.status_code == 200
    cal3 = client.get('/api/calendar?as_of=2026-09-01', headers=ah).json()
    act_obs3 = [o for o in cal3['items'] if o['policy_id'] == 'POL-WL-ACTIVE']
    assert len(act_obs3) == 1
    assert act_obs3[0]['due_at'] == '2026-10-31'

    # 2) 非法跳转全部拦截 409 invalid_watchlist_transition
    for bad_target in ('submitted', 'completed', 'expired'):
        r = client.patch(f"/api/watchlist/{act['id']}", json={'status': bad_target}, headers=ah)
        assert r.status_code == 409, bad_target
        assert r.json()['detail']['code'] == 'invalid_watchlist_transition'

    # 合法流转 evaluating -> preparing -> submitted -> completed
    for st_next in ('preparing', 'submitted', 'completed'):
        ok = client.patch(f"/api/watchlist/{act['id']}", json={'status': st_next}, headers=ah)
        assert ok.status_code == 200, st_next
        assert ok.json()['status'] == st_next

    # 终态回退 -> 409；已办结删除 -> 409 watchlist_completed_immutable
    assert client.patch(f"/api/watchlist/{act['id']}", json={'status': 'preparing'}, headers=ah).status_code == 409
    del_done = client.delete(f"/api/watchlist/{act['id']}", headers=ah)
    assert del_done.status_code == 409
    assert del_done.json()['detail']['code'] == 'watchlist_completed_immutable'

    # 只追加历史 seq 连续递增
    hist = client.get(f"/api/watchlist/{act['id']}/history", headers=ah).json()['history']
    seqs = [h['seq'] for h in hist]
    assert seqs == list(range(1, len(seqs) + 1))
    assert len(seqs) == 6  # created + 2 deadline edits + 3 transitions

    # 3) 未办结项支持取消关注并清理未办结日历 + 审计留痕
    fl = client.post('/api/watchlist', json={'policy_id': 'POL-WL-FLOW', 'target_deadline': '2026-11-01'}, headers=ah).json()
    assert client.patch(f"/api/watchlist/{fl['id']}", json={'status': 'preparing'}, headers=ah).status_code == 200
    assert client.patch(f"/api/watchlist/{fl['id']}", json={'status': 'evaluating'}, headers=ah).status_code == 409
    del_fl = client.delete(f"/api/watchlist/{fl['id']}", headers=ah)
    assert del_fl.status_code == 200
    assert del_fl.json()['removed_calendar_obligations'] == 1
    with session_factory() as s:
        assert s.query(m.AuditLog).filter_by(action='watchlist_delete', target=f"watchlist:{fl['id']}").count() == 1

    # 4) 已失效政策认领直接落 expired 并标红警示；expired 终态不可回退
    cl_item = client.post('/api/watchlist', json={'policy_id': 'POL-WL-CLOSED'}, headers=ah).json()
    assert cl_item['status'] == 'expired'
    assert cl_item['is_expired'] is True
    assert cl_item['policy_inactive'] is True
    assert client.patch(f"/api/watchlist/{cl_item['id']}", json={'status': 'evaluating'}, headers=ah).status_code == 409

    # 5) 跨租户 404 隔离
    t_b = client.post('/api/auth/tenants', json={'name': '租户B', 'code': 'tenant_wl_b'}, headers=ah).json()['id']
    client.post(
        '/api/auth/users',
        json={'username': 'wl_b_u', 'display_name': 'B', 'password': 'UserPass123!', 'role': 'reader', 'tenant_id': t_b},
        headers=ah,
    )
    bh = auth_headers(client.post('/api/auth/login', json={'username': 'wl_b_u', 'password': 'UserPass123!'}).json()['token'])
    assert client.get(f"/api/watchlist/{act['id']}/history", headers=bh).status_code == 404
    assert client.patch(f"/api/watchlist/{act['id']}", json={'owner': '黑客'}, headers=bh).status_code == 404
    assert client.delete(f"/api/watchlist/{act['id']}", headers=bh).status_code == 404
    assert ent_id > 0


def test_watchlist_changes_and_clause_diff_dual_track(
    client, session_factory, admin_token, auth_headers,
) -> None:
    ah, _ent_id = _seed_c7_world(client, session_factory, admin_token, auth_headers)

    # 先只认领无变更政策 POL-WL-ACTIVE -> /api/watchlist/changes 必须为空（无变化不打扰）
    client.post('/api/watchlist', json={'policy_id': 'POL-WL-ACTIVE'}, headers=ah)
    chg_empty = client.get('/api/watchlist/changes', headers=ah)
    assert chg_empty.status_code == 200
    assert chg_empty.json()['total'] == 0
    assert chg_empty.json()['items'] == []

    # 认领失效政策 + 存在 revision_of 的新版政策 -> 两者都进入 changes
    client.post('/api/watchlist', json={'policy_id': 'POL-WL-CLOSED'}, headers=ah)
    client.post('/api/watchlist', json={'policy_id': 'POL-DIFF-NEW'}, headers=ah)
    chg = client.get('/api/watchlist/changes', headers=ah).json()
    chg_pids = {it['policy_id'] for it in chg['items']}
    assert chg_pids == {'POL-WL-CLOSED', 'POL-DIFF-NEW'}
    assert 'POL-WL-ACTIVE' not in chg_pids

    # 无关联版本 diff 诚实返回 has_diff=False
    no_diff = client.get('/api/policies/POL-WL-ACTIVE/diff', headers=ah)
    assert no_diff.status_code == 200
    assert no_diff.json()['has_diff'] is False
    assert '暂无' in (no_diff.json()['message'] or '')

    # compare_to 不存在 -> 404
    assert client.get('/api/policies/POL-DIFF-NEW/diff?compare_to=POL-NONE', headers=ah).status_code == 404

    # 双版本条款级 diff：unchanged / modified / added / removed + inline_spans + [状态:superseded]
    diff_res = client.get('/api/policies/POL-DIFF-NEW/diff', headers=ah)
    assert diff_res.status_code == 200
    diff_body = diff_res.json()
    assert diff_body['has_diff'] is True
    assert diff_body['old_policy']['policy_id'] == 'POL-DIFF-OLD'
    assert diff_body['old_policy']['status_marker'] == '[状态:superseded]'
    assert diff_body['new_policy']['policy_id'] == 'POL-DIFF-NEW'
    assert diff_body['summary']['unchanged'] == 1
    assert diff_body['summary']['modified'] == 1
    assert diff_body['summary']['removed'] == 1
    assert diff_body['summary']['added'] == 1

    # 确认无优先级/资格裁决字段
    for forbidden_key in ('priority_winner', 'applicable_verdict', 'recommended_policy'):
        assert forbidden_key not in diff_body

    mod_item = next(x for x in diff_body['diff_items'] if x['change_type'] == 'modified')
    assert mod_item['old_clause']['status_marker'] == '[状态:superseded]'
    assert any(sp['op'] in ('replace', 'insert', 'delete') for sp in mod_item['inline_spans'])

    # 直接调用 core/clause_diff 校验反向查询（从旧版查也能找到新版）
    with session_factory() as s:
        rev_diff = compute_clause_diff(s, 'POL-DIFF-OLD')
        assert rev_diff['has_diff'] is True
        assert rev_diff['old_policy']['policy_id'] == 'POL-DIFF-OLD'
        assert rev_diff['new_policy']['policy_id'] == 'POL-DIFF-NEW'


def test_c7_modules_have_no_print_or_demo_tenant() -> None:
    targets = [
        Path('core/clause_diff.py'),
        Path('backend/services/watchlist.py'),
        Path('backend/services/calendar.py'),
        Path('backend/routers/watchlist.py'),
        Path('backend/routers/calendar.py'),
    ]
    for p in targets:
        text = p.read_text(encoding='utf-8')
        assert 'print(' not in text, f'{p} contains print('
        assert 'DEMO_TENANT' not in text, f'{p} contains DEMO_TENANT'
