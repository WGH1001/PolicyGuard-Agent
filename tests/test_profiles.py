# -*- coding: utf-8 -*-
"""C2 验收：激活画像读取、人工确认校验、双湃幂等种子与 SEED_DEMO_DATA 开关。"""
from __future__ import annotations

import pytest
from sqlalchemy import func

from backend import models as m
from backend.services.enterprise import ensure_demo_enterprise
from scripts import seed_demo_enterprise


def _seed_dicts(session_factory) -> None:
    with session_factory() as session:
        session.merge(m.Region(region_code='000000', region_name='全国', parent_code=None, level='national'))
        session.merge(m.Region(region_code='110000', region_name='北京市', parent_code='000000', level='provincial'))
        session.merge(m.Industry(industry_code='I', industry_name='信息传输、软件和信息技术服务业', is_selectable=False))
        session.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', parent_code='I', is_selectable=True))
        session.commit()


def test_no_active_profile_returns_404_and_never_leaks(client, session_factory, admin_token, auth_headers):
    _seed_dicts(session_factory)
    ah = auth_headers(admin_token)
    t_resp = client.post('/api/auth/tenants', json={'name': '空画像租户', 'code': 'empty_t'}, headers=ah)
    tid_empty = t_resp.json()['id']
    client.post(
        '/api/auth/users',
        json={
            'username': 'empty_u', 'display_name': '空租户用户',
            'password': 'EmptyUser123!', 'role': 'reader', 'tenant_id': tid_empty,
        },
        headers=ah,
    )
    empty_tok = client.post('/api/auth/login', json={'username': 'empty_u', 'password': 'EmptyUser123!'}).json()['token']
    empty_h = auth_headers(empty_tok)

    # 演示租户建并激活一个企业
    demo_ent = client.post('/api/enterprises', json={'name': '演示企业'}, headers=ah).json()['id']
    client.post(f'/api/enterprises/{demo_ent}/activate', headers=ah)

    # 空租户仍返回 404 no_active_enterprise，绝不串档
    miss = client.get('/api/profiles/active', headers=empty_h)
    assert miss.status_code == 404
    assert miss.json()['detail']['code'] == 'no_active_enterprise'


def test_confirm_profile_validates_dicts_and_resets_on_edit(client, session_factory, admin_token, auth_headers):
    _seed_dicts(session_factory)
    ah = auth_headers(admin_token)
    ent_id = client.post('/api/enterprises', json={'name': '待确认企业'}, headers=ah).json()['id']

    # 缺地区/行业 -> 422
    bad_req = client.post(
        f'/api/enterprises/{ent_id}/profile/confirm',
        json={'region_code': '', 'industry_code': 'I65'},
        headers=ah,
    )
    assert bad_req.status_code == 422
    assert bad_req.json()['detail']['code'] == 'required_field_missing'

    # 非可选门类编码 -> 422 invalid_industry_code
    bad_ind = client.post(
        f'/api/enterprises/{ent_id}/profile/confirm',
        json={'region_code': '110000', 'industry_code': 'I'},
        headers=ah,
    )
    assert bad_ind.status_code == 422
    assert bad_ind.json()['detail']['code'] == 'invalid_industry_code'

    # 正常确认；空字段即使传 KNOWN 也必须保持 UNKNOWN
    ok = client.post(
        f'/api/enterprises/{ent_id}/profile/confirm',
        json={
            'region_code': '110000',
            'industry_code': 'I65',
            'scale': None,
            'policy_types': ['资质认定'],
            'keywords': ['网络安全'],
            'qualifications': ['高新技术企业'],
            'attributes': {'scale': 'KNOWN', 'employee_count': 'KNOWN'},
        },
        headers=ah,
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body['profile_status'] == 'confirmed'
    assert body['confirmed_at'] is not None
    assert body['attribute_status']['region_code'] == 'KNOWN'
    assert body['attribute_status']['scale'] == 'UNKNOWN'
    assert body['attribute_status']['employee_count'] == 'UNKNOWN'

    # 修改核心匹配字段后应退回 draft 待重确认
    patched = client.patch(f'/api/enterprises/{ent_id}', json={'scale': '中小企业'}, headers=ah)
    assert patched.status_code == 200
    assert patched.json()['profile_status'] == 'draft'
    assert patched.json()['confirmed_at'] is None


def test_seed_demo_enterprise_disabled_switch_and_idempotency(engine, session_factory, monkeypatch):
    _seed_dicts(session_factory)
    db_url = str(engine.url)

    # SEED_DEMO_DATA=0 时不写任何行且退出码 0
    monkeypatch.setenv('SEED_DEMO_DATA', '0')
    rc = seed_demo_enterprise.main(['--database-url', db_url])
    assert rc == 0
    with session_factory() as session:
        assert session.query(func.count(m.Enterprise.id)).scalar() == 0

    # 开启后连跑两次保持幂等 1 行，且无激活企业时自动激活双湃
    monkeypatch.setenv('SEED_DEMO_DATA', '1')
    assert seed_demo_enterprise.main(['--database-url', db_url]) == 0
    assert seed_demo_enterprise.main(['--database-url', db_url]) == 0

    with session_factory() as session:
        rows = session.query(m.Enterprise).all()
        assert len(rows) == 1
        ent = rows[0]
        assert ent.name == '北京双湃智安'
        assert ent.region_code == '110000'
        assert ent.industry_code == 'I65'
        assert ent.is_active is True
        assert ent.profile_status == 'confirmed'
        prof = session.query(m.EnterpriseProfile).filter_by(enterprise_id=ent.id).first()
        assert prof is not None
        assert prof.scale == '中小企业'
        assert prof.policy_types == ['资质认定', '财政补贴', '税收优惠', '研发创新']
        assert prof.attributes['policy_types'] == 'KNOWN'
        assert '高新技术企业' in prof.qualifications
        assert '科技型中小企业' in prof.qualifications
        assert '网络安全' in prof.keywords
        assert '数据安全' in prof.keywords
        assert '人工智能' in prof.keywords
        assert prof.attributes['employee_count'] == 'UNKNOWN'
        assert prof.attributes['unified_social_credit_code'] == 'UNKNOWN'
        assert prof.provenance['source'] == 'seed'


def test_seed_demo_enterprise_does_not_preempt_existing_active(session_factory, monkeypatch):
    _seed_dicts(session_factory)
    monkeypatch.setenv('SEED_DEMO_DATA', '1')
    with session_factory() as session:
        tenant = session.query(m.Tenant).filter_by(code='policyguard').first()
        other = m.Enterprise(
            tenant_id=tenant.id,
            name='用户已激活企业',
            region_code='110000',
            industry_code='I65',
            is_active=True,
            profile_status='confirmed',
        )
        session.add(other)
        session.commit()

        result = ensure_demo_enterprise(session)
        session.commit()
        assert result['is_active'] is False

        other_row = session.query(m.Enterprise).filter_by(name='用户已激活企业').first()
        demo_row = session.query(m.Enterprise).filter_by(name='北京双湃智安').first()
        assert other_row.is_active is True
        assert demo_row.is_active is False


def test_seed_demo_enterprise_errors_when_tenant_missing(tmp_path, monkeypatch):
    from backend.database import create_schema, get_engine, get_session_factory

    eng = get_engine(f'sqlite:///{(tmp_path / "empty.db").as_posix()}')
    create_schema(eng)
    monkeypatch.setenv('SEED_DEMO_DATA', '1')
    with get_session_factory(eng)() as session:
        with pytest.raises(RuntimeError, match='init_db'):
            ensure_demo_enterprise(session)


def test_seed_demo_enterprise_preserves_custom_policy_types_and_fills_empty(session_factory, monkeypatch):
    _seed_dicts(session_factory)
    monkeypatch.setenv('SEED_DEMO_DATA', '1')
    expected_defaults = ['资质认定', '财政补贴', '税收优惠', '研发创新']

    with session_factory() as session:
        ensure_demo_enterprise(session)
        session.commit()

        # 原有 policy_types 为空列表 [] 时自动补写默认 4 类
        prof = session.query(m.EnterpriseProfile).first()
        prof.policy_types = []
        session.commit()
        ensure_demo_enterprise(session)
        session.commit()
        session.refresh(prof)
        assert prof.policy_types == expected_defaults
        assert prof.attributes['policy_types'] == 'KNOWN'

        # 原有 policy_types 为 None 时同样补写默认 4 类
        prof.policy_types = None
        session.commit()
        ensure_demo_enterprise(session)
        session.commit()
        session.refresh(prof)
        assert prof.policy_types == expected_defaults
        assert prof.attributes['policy_types'] == 'KNOWN'

        # 用户手改过非空 policy_types 后，重跑种子绝不覆盖
        prof.policy_types = ['合规义务', '融资支持']
        session.commit()
        ensure_demo_enterprise(session)
        session.commit()
        session.refresh(prof)
        assert prof.policy_types == ['合规义务', '融资支持']
        assert prof.attributes['policy_types'] == 'KNOWN'
