# -*- coding: utf-8 -*-
"""C7 · 申报日历、T-30/7/3/1 精确边界矩阵、两类义务区分与幂等同步离线测试。"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from backend import models as m
from backend.services.calendar import classify_obligation, compute_remind_level


def _seed_calendar_world(client, session_factory, admin_token, auth_headers):
    with session_factory() as s:
        s.merge(m.Region(region_code='000000', region_name='全国', level='national'))
        s.merge(m.Region(region_code='110000', region_name='北京市', parent_code='000000', level='provincial'))
        s.merge(m.Industry(industry_code='I', industry_name='信息传输', is_selectable=False))
        s.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', parent_code='I', is_selectable=True))
        s.flush()

        # 机会型窗口政策（3 批次）
        s.merge(m.Policy(
            policy_id='POL-CAL-WIN', title='北京市高新技术企业认定申报通知', issuer='市科委',
            policy_type='资质认定', region_code='110000', region_name='北京市', status='active',
            source_url='https://www.beijing.gov.cn/cal-win',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text='分三批受理高新技术企业认定。', raw_text_available=True,
        ))
        # 强制性合规义务（无截止日，有施行起始日）
        s.merge(m.Policy(
            policy_id='POL-CAL-COMP', title='网络安全与数据安全合规要求', issuer='国家网信办',
            policy_type='合规义务', region_code='000000', region_name='全国', status='active',
            effective_from=date(2025, 1, 1),
            source_url='https://www.cac.gov.cn/cal-comp',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text='开展年度数据安全风险评估。', raw_text_available=True,
        ))
        # 标题含「复核」 -> mandatory_compliance / review
        s.merge(m.Policy(
            policy_id='POL-CAL-REV', title='专精特新小巨人企业复核通知', issuer='工信部',
            policy_type='资质认定', region_code='000000', region_name='全国', status='active',
            deadline=date(2026, 8, 4),
            source_url='https://www.miit.gov.cn/cal-rev',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text='有效期满三年须参加复核。', raw_text_available=True,
        ))
        # 无窗口同时带 policy.deadline 的补贴政策
        s.merge(m.Policy(
            policy_id='POL-CAL-MERGE', title='北京市首版次软件补贴申报', issuer='市经信局',
            policy_type='财政补贴', region_code='110000', region_name='北京市', status='active',
            deadline=date(2026, 9, 15),
            source_url='https://www.beijing.gov.cn/cal-merge',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text='最高支持200万元。', raw_text_available=True,
        ))
        s.flush()

        for idx, (op, cl, bn) in enumerate([
            (date(2026, 7, 1), date(2026, 7, 31), '第一批'),
            (date(2026, 7, 15), date(2026, 8, 2), '第二批'),
            (date(2026, 8, 10), date(2026, 8, 31), '第三批'),
        ], start=1):
            s.merge(m.ApplicationWindow(
                window_id=f'WIN-CAL-{idx}', policy_id='POL-CAL-WIN',
                batch_no=bn, open_at=op, close_at=cl,
            ))
        s.commit()

    ah = auth_headers(admin_token)
    ent = client.post('/api/enterprises', json={'name': '北京双湃智安'}, headers=ah).json()
    client.post(f"/api/enterprises/{ent['id']}/activate", headers=ah)
    client.post(
        f"/api/enterprises/{ent['id']}/profile/confirm",
        json={'region_code': '110000', 'industry_code': 'I65'},
        headers=ah,
    )
    return ah, ent['id']


@pytest.mark.parametrize(
    'delta,expected_level',
    [
        (-1, 'overdue'),
        (0, 'T-1'),
        (1, 'T-1'),
        (2, 'T-3'),
        (3, 'T-3'),
        (4, 'T-7'),
        (7, 'T-7'),
        (8, 'T-30'),
        (30, 'T-30'),
        (31, 'upcoming'),
        (None, 'no_due_date'),
    ],
)
def test_remind_level_exact_boundary_matrix(delta: int | None, expected_level: str) -> None:
    as_of = date(2026, 8, 1)
    due = None if delta is None else (as_of + timedelta(days=delta))
    days_left, level, label = compute_remind_level(due, as_of)
    assert level == expected_level
    if delta is None:
        assert days_left is None
    else:
        assert days_left == delta
    if delta == 0:
        assert label == '今日截止'


def test_calendar_types_sync_idempotency_merge_and_isolation(
    client, session_factory, admin_token, auth_headers,
) -> None:
    ah, _ent_id = _seed_calendar_world(client, session_factory, admin_token, auth_headers)

    # 分类断言：征求意见同样归入 mandatory_compliance
    sample_consult = m.Policy(policy_id='TMP-C', title='某办法公开征求意见通知', policy_type='政策指引')
    assert classify_obligation(sample_consult) == ('mandatory_compliance', 'consultation')

    # 认领窗口型 + 合规型 + 复核型 + 无窗口合并型
    assert client.post('/api/watchlist', json={'policy_id': 'POL-CAL-WIN'}, headers=ah).status_code == 201
    assert client.post('/api/watchlist', json={'policy_id': 'POL-CAL-COMP'}, headers=ah).status_code == 201
    assert client.post('/api/watchlist', json={'policy_id': 'POL-CAL-REV'}, headers=ah).status_code == 201
    assert client.post(
        '/api/watchlist',
        json={'policy_id': 'POL-CAL-MERGE', 'target_deadline': '2026-08-20'},
        headers=ah,
    ).status_code == 201

    # 幂等同步：连跑两次行数完全不变（含 window_id IS NULL 行）
    s1 = client.post('/api/calendar/sync', json={'as_of': '2026-08-01'}, headers=ah)
    assert s1.status_code == 200
    s2 = client.post('/api/calendar/sync', json={'as_of': '2026-08-01'}, headers=ah)
    assert s2.status_code == 200
    assert s2.json()['created'] == 0
    assert s2.json()['updated'] == 0
    assert s2.json()['total'] == s1.json()['total'] == 6  # 3 win + 1 comp + 1 rev + 1 merge

    cal = client.get('/api/calendar?as_of=2026-08-01', headers=ah).json()
    assert cal['total'] == 6
    assert cal['counts']['opportunity_window'] == 4
    assert cal['counts']['mandatory_compliance'] == 2
    assert cal['counts']['overdue'] == 1   # 2026-07-31 (-1)
    assert cal['counts']['T-1'] == 1       # 2026-08-02 (+1)
    assert cal['counts']['T-3'] == 1       # 2026-08-04 (+3)
    assert cal['counts']['T-30'] == 2      # 2026-08-20 (+19), 2026-08-31 (+30)
    assert cal['counts']['no_due_date'] == 1

    # 核查无窗口合并优先级 & window_phase
    merge_row = next(it for it in cal['items'] if it['policy_id'] == 'POL-CAL-MERGE')
    assert merge_row['due_at'] == '2026-08-20'
    assert merge_row['window_id'] is None

    win_by_batch = {it['batch_no']: it for it in cal['items'] if it['policy_id'] == 'POL-CAL-WIN'}
    assert win_by_batch['第一批']['window_phase'] == 'closed'
    assert win_by_batch['第二批']['window_phase'] == 'open'
    assert win_by_batch['第三批']['window_phase'] == 'not_open'

    # 合规义务保留施行起始日说明，无假截止日
    comp_row = next(it for it in cal['items'] if it['policy_id'] == 'POL-CAL-COMP')
    assert comp_row['due_at'] is None
    assert comp_row['obligation_type'] == 'mandatory_compliance'
    assert '2025-01-01' in (comp_row['note'] or '')

    # 标记 done 后重跑 sync 不被覆盖，且不计入待办红点预警
    w2 = win_by_batch['第二批']
    p_done = client.patch(
        f"/api/calendar/obligations/{w2['id']}",
        json={'status': 'done', 'as_of': '2026-08-01'},
        headers=ah,
    )
    assert p_done.status_code == 200
    assert p_done.json()['status'] == 'done'
    assert p_done.json()['days_left'] == 1

    client.post('/api/calendar/sync', json={'as_of': '2026-08-01'}, headers=ah)
    cal_after = client.get('/api/calendar?as_of=2026-08-01', headers=ah).json()
    assert cal_after['counts']['done'] == 1
    assert cal_after['counts']['T-1'] == 0  # 已处理不计入红点预警

    # 月份筛选 + 参数校验
    aug = client.get('/api/calendar?as_of=2026-08-01&month=2026-08', headers=ah).json()
    assert aug['total'] == 4
    assert client.get('/api/calendar?as_of=bad-date', headers=ah).status_code == 422
    assert client.get('/api/calendar?tenant_id=9', headers=ah).status_code == 422
    assert client.patch(
        f"/api/calendar/obligations/{w2['id']}", json={'status': 'invalid'}, headers=ah,
    ).status_code == 422

    # 跨租户 404
    t_b = client.post('/api/auth/tenants', json={'name': '租户B', 'code': 'tenant_cal_b'}, headers=ah).json()['id']
    client.post(
        '/api/auth/users',
        json={'username': 'cal_b_u', 'display_name': 'B', 'password': 'UserPass123!', 'role': 'reader', 'tenant_id': t_b},
        headers=ah,
    )
    bh = auth_headers(client.post('/api/auth/login', json={'username': 'cal_b_u', 'password': 'UserPass123!'}).json()['token'])
    assert client.patch(f"/api/calendar/obligations/{w2['id']}", json={'status': 'pending'}, headers=bh).status_code == 404
