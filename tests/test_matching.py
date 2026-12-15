# -*- coding: utf-8 -*-
"""C4 验收：确定性 Decimal 匹配引擎 12 组测试向量、link_only 透出、租户隔离、快照防过期与实库 <200ms。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
import time

import pytest

from backend import models as m
from backend.database import create_schema, get_engine, get_session_factory, init_db
from backend.services.enterprise import ensure_demo_enterprise
from backend.services import matching as match_svc
from core.matching import (LINK_ONLY_LABEL, load_matching_weights, rank_matches,
                           region_prefix, score_pair)
from scripts.import_pi_export import import_package, load_package

PACKAGE_DIR = Path(__file__).resolve().parents[1] / 'data' / 'migration' / 'pi_export_20261211'
AS_OF = date(2026, 6, 1)


def _policy(**overrides) -> dict:
    base = {
        'policy_id': 'POL-TEST-1',
        'title': '测试政策标题',
        'issuer': '测试部委',
        'document_no': '测试〔2026〕1号',
        'region_code': '000000',
        'region_name': '全国',
        'policy_type': '资质认定',
        'source_url': 'https://example.gov.cn/p1',
        'status': 'active',
        'published_at': date(2026, 1, 1),
        'effective_from': date(2026, 1, 1),
        'effective_to': date(2027, 12, 31),
        'deadline': date(2026, 12, 31),
        'raw_text': '本政策支持软件研发与网络安全创新。',
        'content_status': 'full_text',
        'body_status_label': None,
        'auto_interpretation_enabled': True,
    }
    base.update(overrides)
    return base


def _profile(**overrides) -> dict:
    base = {
        'region_code': '110000',
        'industry_code': 'I65',
        'policy_types': ['资质认定'],
        'keywords': [],
    }
    base.update(overrides)
    return base


def test_matching_weights_are_decimal():
    w = load_matching_weights()
    for field_name in (
        'region_national', 'region_provincial', 'region_local',
        'industry_matched', 'industry_missing',
        'policy_type_matched', 'policy_type_missing', 'policy_type_unmatched',
        'keyword_per_hit', 'timeliness_with_deadline', 'timeliness_open_ended',
        'timeliness_closed', 'decay_missing_industry', 'decay_missing_policy_type',
        'threshold_strong', 'threshold_possible',
    ):
        assert isinstance(getattr(w, field_name), Decimal), field_name


def test_vector_01_national_industry_type_strong():
    res = score_pair(_profile(), _policy(), ['I65'], as_of=AS_OF)
    assert res is not None
    assert res['score'] == Decimal('0.7500')
    assert res['relevance'] == 'strong'
    assert isinstance(res['score'], Decimal)
    assert res['match_reasons']


def test_vector_02_national_other_type_possible():
    res = score_pair(_profile(), _policy(policy_type='其他'), ['I65'], as_of=AS_OF)
    assert res is not None
    assert res['score'] == Decimal('0.5500')
    assert res['relevance'] == 'possible'


def test_vector_03_keyword_cap_at_three():
    prof = _profile(policy_types=['资质认定'], keywords=['网络安全', '数据安全', '人工智能', '信创'])
    pol = _policy(
        policy_type='其他',
        raw_text='覆盖网络安全、数据安全、人工智能和信创四个方向。',
    )
    res = score_pair(prof, pol, ['I65'], as_of=AS_OF)
    assert res is not None
    # 0.20 + 0.30 + 0 + 0.15(3*0.05) + 0.05 = 0.70
    assert res['score'] == Decimal('0.7000')
    assert res['score_breakdown']['keyword'] == Decimal('0.1500')
    assert len(res['matched_keywords']) == 3
    assert res['relevance'] == 'strong'


def test_vector_04_exact_threshold_040_possible():
    # (0.20 + 0.10 + 0.00 + 0.15 + 0.05) * 0.80 = 0.4000
    prof = _profile(policy_types=['资质认定'], keywords=['网络安全', '数据安全', '人工智能'])
    pol = _policy(policy_type='其他', raw_text='网络安全 数据安全 人工智能')
    res = score_pair(prof, pol, [], as_of=AS_OF)
    assert res is not None
    assert res['score'] == Decimal('0.4000')
    assert res['relevance'] == 'possible'


def test_vector_05_and_06_missing_industry_and_type_decay():
    only_no_ind = score_pair(_profile(), _policy(), [], as_of=AS_OF)
    assert only_no_ind is not None
    assert only_no_ind['score_breakdown']['industry'] == Decimal('0.1000')
    assert only_no_ind['score_breakdown']['decay'] == Decimal('0.8000')

    only_no_type = score_pair(_profile(), _policy(policy_type=None), ['I65'], as_of=AS_OF)
    assert only_no_type is not None
    assert only_no_type['score_breakdown']['policy_type'] == Decimal('0.0800')
    assert only_no_type['score_breakdown']['decay'] == Decimal('0.8000')

    both_missing = score_pair(_profile(), _policy(policy_type=''), [], as_of=AS_OF)
    assert both_missing is not None
    assert both_missing['score_breakdown']['decay'] == Decimal('0.6400')


def test_vector_07_and_08_region_direction():
    assert region_prefix('000000') == '00'
    assert region_prefix('110000') == '11'
    assert region_prefix('210100') == '2101'
    assert region_prefix('110115') == '110115'

    # 北京全市画像 vs 大兴区政策 -> 不匹配
    beijing_prof = _profile(region_code='110000')
    daxing_pol = _policy(region_code='110115', region_name='北京市大兴区')
    assert score_pair(beijing_prof, daxing_pol, ['I65'], as_of=AS_OF) is None

    # 大兴区画像 vs 北京市政策 -> 匹配（省级 0.25）
    daxing_prof = _profile(region_code='110115')
    beijing_pol = _policy(region_code='110000', region_name='北京市')
    res = score_pair(daxing_prof, beijing_pol, ['I65'], as_of=AS_OF)
    assert res is not None
    assert res['score_breakdown']['region'] == Decimal('0.2500')


def test_vector_09_and_10_closed_filter_and_cap_low():
    expired_pol = _policy(deadline=date(2026, 5, 1))
    assert score_pair(_profile(), expired_pol, ['I65'], as_of=AS_OF, include_closed=False) is None

    capped = score_pair(_profile(), expired_pol, ['I65'], as_of=AS_OF, include_closed=True)
    assert capped is not None
    assert capped['window_closed'] is True
    assert capped['window_reason'] == '已过截止日'
    assert capped['relevance'] == 'low'
    assert capped['score_breakdown']['timeliness'] == Decimal('0.0000')
    assert any('窗口状态' in r for r in capped['match_reasons'])

    # effective_to / effective_from / status
    assert score_pair(
        _profile(), _policy(deadline=None, effective_to=date(2026, 5, 31)), ['I65'],
        as_of=AS_OF, include_closed=True,
    )['window_reason'] == '已过适用期'
    assert score_pair(
        _profile(), _policy(deadline=None, effective_from=date(2026, 7, 1)), ['I65'],
        as_of=AS_OF, include_closed=True,
    )['window_reason'] == '未生效'
    assert score_pair(
        _profile(), _policy(status='closed'), ['I65'],
        as_of=AS_OF, include_closed=True,
    )['window_reason'] == '状态=closed'


def test_vector_11_timeliness_weights():
    with_dl = score_pair(_profile(), _policy(deadline=date(2026, 9, 1)), ['I65'], as_of=AS_OF)
    no_dl = score_pair(_profile(), _policy(deadline=None), ['I65'], as_of=AS_OF)
    closed = score_pair(_profile(), _policy(deadline=date(2026, 1, 1)), ['I65'], as_of=AS_OF, include_closed=True)
    assert with_dl['score_breakdown']['timeliness'] == Decimal('0.0500')
    assert no_dl['score_breakdown']['timeliness'] == Decimal('0.0300')
    assert closed['score_breakdown']['timeliness'] == Decimal('0.0000')


def test_vector_12_stable_sorting():
    p_late = score_pair(_profile(), _policy(policy_id='POL-B', deadline=date(2026, 12, 1)), ['I65'], as_of=AS_OF)
    p_early_b = score_pair(_profile(), _policy(policy_id='POL-C', deadline=date(2026, 8, 1)), ['I65'], as_of=AS_OF)
    p_early_a = score_pair(_profile(), _policy(policy_id='POL-A', deadline=date(2026, 8, 1)), ['I65'], as_of=AS_OF)
    ranked = rank_matches([p_late, p_early_b, p_early_a])
    assert [it['policy_id'] for it in ranked] == ['POL-A', 'POL-C', 'POL-B']


def test_link_only_raw_text_none_is_safe_and_explicit():
    pol = _policy(
        title='网络安全产业扶持通知',
        raw_text=None,
        content_status='link_only',
        body_status_label=None,
        auto_interpretation_enabled=True,  # 守卫必须强制置 False
    )
    res = score_pair(_profile(keywords=['网络安全']), pol, ['I65'], as_of=AS_OF)
    assert res is not None
    assert res['matched_keywords'] == ['网络安全']
    assert res['content_status'] == 'link_only'
    assert res['body_status_label'] == LINK_ONLY_LABEL
    assert res['auto_interpretation_enabled'] is False


def test_industry_hard_filter_excludes_disjoint():
    assert score_pair(_profile(industry_code='I65'), _policy(), ['C34'], as_of=AS_OF) is None


def test_api_isolation_decimal_serialization_and_snapshot_freshness(client, session_factory, admin_token, auth_headers):
    ah = auth_headers(admin_token)
    with session_factory() as session:
        session.merge(m.Region(region_code='000000', region_name='全国', level='national'))
        session.merge(m.Region(region_code='110000', region_name='北京市', parent_code='000000', level='provincial'))
        session.merge(m.Industry(industry_code='I', industry_name='信息传输', is_selectable=False))
        session.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', parent_code='I', is_selectable=True))
        session.merge(m.Policy(
            policy_id='POL-API-1',
            title='全国软件资质认定通知',
            issuer='工信部',
            region_code='000000',
            region_name='全国',
            policy_type='资质认定',
            status='active',
            deadline=date.today() + timedelta(days=15),
            raw_text='支持软件和网络安全企业。',
            raw_text_available=True,
            content_status='full_text',
            auto_interpretation_enabled=True,
        ))
        session.merge(m.PolicyIndustry(policy_id='POL-API-1', industry_code='I65', industry_name='软件和信息技术服务业'))
        session.commit()

    # 未登录 401
    assert client.get('/api/matches').status_code == 401
    assert client.get('/api/matches/summary').status_code == 401

    # 无激活企业 -> /api/matches 404; /summary 200 active=False
    miss = client.get('/api/matches', headers=ah)
    assert miss.status_code == 404 and miss.json()['detail']['code'] == 'no_active_enterprise'
    s0 = client.get('/api/matches/summary', headers=ah)
    assert s0.status_code == 200 and s0.json()['active'] is False

    # tenant_id 注入 -> 422
    inj = client.get('/api/matches?tenant_id=2', headers=ah)
    assert inj.status_code == 422 and inj.json()['detail']['code'] == 'tenant_id_not_allowed'

    # 创建草稿企业并激活 -> 未确认画像 409
    ent = client.post('/api/enterprises', json={'name': '匹配测试企业', 'region_code': '110000', 'industry_code': 'I65'}, headers=ah).json()
    client.post(f"/api/enterprises/{ent['id']}/activate", headers=ah)
    unconf = client.get('/api/matches', headers=ah)
    assert unconf.status_code == 409 and unconf.json()['detail']['code'] == 'profile_not_confirmed'
    s1 = client.get('/api/matches/summary', headers=ah)
    assert s1.status_code == 200 and s1.json()['active'] is True and s1.json()['confirmed'] is False

    # 确认画像 -> 定点字符串序列化校验
    client.post(
        f"/api/enterprises/{ent['id']}/profile/confirm",
        json={
            'region_code': '110000',
            'industry_code': 'I65',
            'policy_types': ['资质认定'],
            'keywords': ['网络安全'],
        },
        headers=ah,
    )
    res = client.get('/api/matches', headers=ah)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body['counts']['strong'] == 1
    item = body['items'][0]
    assert item['score'] == '0.8000'
    assert isinstance(item['score'], str)
    assert item['score_breakdown']['region'] == '0.2000'
    assert isinstance(item['score_breakdown']['keyword'], str)

    # 刷快照后 /summary 命中 snapshot 且数字严格一致
    ref = client.post('/api/matches/refresh', json={}, headers=ah)
    assert ref.status_code == 200
    s_snap = client.get('/api/matches/summary', headers=ah).json()
    assert s_snap['source'] == 'snapshot'
    assert s_snap['counts']['strong'] == 1
    assert s_snap['due_soon_count'] == 1

    # 传不同 as_of 日期 -> 不复用快照，走 live
    other_day = (date.today() + timedelta(days=40)).isoformat()
    s_other = client.get(f'/api/matches/summary?as_of={other_day}', headers=ah).json()
    assert s_other['source'] == 'live'
    assert s_other['counts']['strong'] == 0

    # 画像 updated_at 晚于快照 computed_at -> 不复用快照，走 live
    with session_factory() as session:
        prof = session.query(m.EnterpriseProfile).filter_by(enterprise_id=ent['id']).first()
        prof.updated_at = datetime.now() + timedelta(minutes=5)
        session.commit()
    s_stale = client.get('/api/matches/summary', headers=ah).json()
    assert s_stale['source'] == 'live'

    # 刷回新鲜快照后，模拟全局政策库增量导入（新增政策 + 更新批次时间戳）-> 不复用旧快照，自动走 live
    with session_factory() as session:
        prof = session.query(m.EnterpriseProfile).filter_by(enterprise_id=ent['id']).first()
        prof.updated_at = datetime.now() - timedelta(minutes=5)
        session.commit()
    assert client.post('/api/matches/refresh', json={}, headers=ah).status_code == 200
    assert client.get('/api/matches/summary', headers=ah).json()['source'] == 'snapshot'

    with session_factory() as session:
        session.merge(m.Policy(
            policy_id='POL-API-2',
            title='新增全国软件补贴通知',
            issuer='工信部',
            region_code='000000',
            region_name='全国',
            policy_type='资质认定',
            status='active',
            deadline=date.today() + timedelta(days=10),
            raw_text='支持软件和网络安全企业研发。',
            raw_text_available=True,
            content_status='full_text',
            auto_interpretation_enabled=True,
        ))
        session.merge(m.PolicyIndustry(policy_id='POL-API-2', industry_code='I65', industry_name='软件和信息技术服务业'))
        session.commit()
    s_after_import = client.get('/api/matches/summary', headers=ah).json()
    assert s_after_import['source'] == 'live'
    assert s_after_import['counts']['strong'] == 2
    assert s_after_import['due_soon_count'] == 2

    # 刷快照后恢复命中 snapshot，再模拟单条政策变更（总数不变但 updated_at 更新）-> 自动走 live
    assert client.post('/api/matches/refresh', json={}, headers=ah).status_code == 200
    assert client.get('/api/matches/summary', headers=ah).json()['source'] == 'snapshot'
    with session_factory() as session:
        pol2 = session.get(m.Policy, 'POL-API-2')
        pol2.status = 'closed'
        pol2.updated_at = datetime.now() + timedelta(minutes=1)
        session.commit()
    s_after_update = client.get('/api/matches/summary', headers=ah).json()
    assert s_after_update['source'] == 'live'
    assert s_after_update['counts']['strong'] == 1
    assert s_after_update['due_soon_count'] == 1
    assert s_after_update['counts']['closed_excluded'] == 1

    # 跨租户 profile_id -> 404
    t_b = client.post('/api/auth/tenants', json={'name': '租户B', 'code': 'tenant_m_b'}, headers=ah).json()['id']
    client.post(
        '/api/auth/users',
        json={'username': 'u_m_b', 'display_name': 'B用户', 'password': 'UserPass123!', 'role': 'reader', 'tenant_id': t_b},
        headers=ah,
    )
    tok_b = client.post('/api/auth/login', json={'username': 'u_m_b', 'password': 'UserPass123!'}).json()['token']
    hb = auth_headers(tok_b)
    cross = client.get(f"/api/matches?profile_id={ent['id']}", headers=hb)
    assert cross.status_code == 404 and cross.json()['detail']['code'] == 'enterprise_not_found'


@pytest.mark.skipif(not PACKAGE_DIR.is_dir(), reason='PI 导出包不在本地')
def test_real_corpus_167_policies_performance_and_link_only(tmp_path, monkeypatch):
    monkeypatch.setenv('SEED_DEMO_DATA', '1')
    db_file = tmp_path / 'c4_real.db'
    eng = get_engine(f'sqlite:///{db_file.as_posix()}')
    init_db(eng)
    create_schema(eng)
    sf = get_session_factory(eng)
    pkg = load_package(PACKAGE_DIR)
    with sf() as session:
        import_package(session, pkg)
        ensure_demo_enterprise(session)
        session.commit()

    with sf() as session:
        tenant = session.query(m.Tenant).filter_by(code='policyguard').first()
        t0 = time.perf_counter()
        result = match_svc.query_matches(session, tenant.id, include_closed=True)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert result['total_policies_scanned'] == 167
        assert elapsed_ms < 200.0, f'匹配耗时超标: {elapsed_ms:.1f}ms'
        assert all(it['match_reasons'] for it in result['items'])
        for it in result['items']:
            if it['content_status'] == 'link_only':
                assert it['body_status_label'] == LINK_ONLY_LABEL
                assert it['auto_interpretation_enabled'] is False


def test_matching_modules_have_no_print():
    root = Path(__file__).resolve().parents[1]
    for rel in ('core/matching.py', 'backend/services/matching.py'):
        text = (root / rel).read_text(encoding='utf-8')
        assert 'print(' not in text, f'{rel} 不得包含 print()'
