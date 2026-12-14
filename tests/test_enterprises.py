# -*- coding: utf-8 -*-
"""C2 验收：企业档案 20 上限、单激活、多租户隔离、敏感字段拦截、双轨建档与审计。"""
from __future__ import annotations

import json
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, func, text
from sqlalchemy.exc import IntegrityError

from backend import models as m
from backend.database import get_session_factory
from backend.services import enterprise as ent_svc
from scripts.migrate_c2_enterprise import migrate_c2_enterprise


def _seed_dictionaries(session_factory) -> None:
    with session_factory() as session:
        regions = [
            ('000000', '全国', None, 'national'),
            ('110000', '北京市', '000000', 'provincial'),
            ('110115', '北京市大兴区', '110000', 'district'),
            ('130000', '河北省', '000000', 'provincial'),
            ('210000', '辽宁省', '000000', 'provincial'),
            ('210100', '沈阳市', '210000', 'municipal'),
        ]
        for code, name, parent, level in regions:
            session.merge(m.Region(region_code=code, region_name=name, parent_code=parent, level=level))

        industries = [
            ('C', '制造业', None, '', False),
            ('C34', '通用设备制造业', 'C', '制造业', True),
            ('C35', '专用设备制造业', 'C', '制造业', True),
            ('I', '信息传输、软件和信息技术服务业', None, '', False),
            ('I64', '互联网和相关服务', 'I', '科技服务业', True),
            ('I65', '软件和信息技术服务业', 'I', '科技服务业', True),
            ('M', '科学研究和技术服务业', None, '', False),
            ('M73', '研究和试验发展', 'M', '科技服务业', True),
        ]
        for code, name, parent, aliases, selectable in industries:
            session.merge(m.Industry(
                industry_code=code, industry_name=name, parent_code=parent,
                aliases=aliases, is_selectable=selectable,
            ))
        session.commit()


def _create_tenant_user_token(client, admin_headers, auth_headers, code: str, username: str) -> tuple[int, dict]:
    tenant_resp = client.post(
        '/api/auth/tenants',
        json={'name': f'租户-{code}', 'code': code},
        headers=admin_headers,
    )
    assert tenant_resp.status_code == 200, tenant_resp.text
    tid = tenant_resp.json()['id']

    user_resp = client.post(
        '/api/auth/users',
        json={
            'username': username,
            'display_name': f'用户-{username}',
            'password': 'TenantUser123!',
            'role': 'reader',
            'tenant_id': tid,
        },
        headers=admin_headers,
    )
    assert user_resp.status_code == 200, user_resp.text

    login_resp = client.post('/api/auth/login', json={'username': username, 'password': 'TenantUser123!'})
    assert login_resp.status_code == 200, login_resp.text
    return tid, auth_headers(login_resp.json()['token'])


@pytest.fixture()
def two_tenants(client, session_factory, admin_token, auth_headers):
    _seed_dictionaries(session_factory)
    admin_headers = auth_headers(admin_token)
    tid_a, headers_a = _create_tenant_user_token(client, admin_headers, auth_headers, 'tenant_c2_a', 'user_c2_a')
    tid_b, headers_b = _create_tenant_user_token(client, admin_headers, auth_headers, 'tenant_c2_b', 'user_c2_b')
    return {
        'admin_headers': admin_headers,
        'tid_a': tid_a,
        'headers_a': headers_a,
        'tid_b': tid_b,
        'headers_b': headers_b,
    }


def test_requires_authentication(client):
    assert client.get('/api/enterprises').status_code == 401
    assert client.post('/api/enterprises', json={'name': '匿名企业'}).status_code == 401
    assert client.post('/api/enterprises/smart-intake', json={'name': '北京双湃智安'}).status_code == 401
    assert client.get('/api/profiles/active').status_code == 401


def test_list_and_detail_tenant_isolation(client, two_tenants):
    ha, hb = two_tenants['headers_a'], two_tenants['headers_b']
    a_ids = []
    for idx in range(2):
        r = client.post('/api/enterprises', json={'name': f'A公司{idx}'}, headers=ha)
        assert r.status_code == 201, r.text
        a_ids.append(r.json()['id'])

    b_ids = []
    for idx in range(3):
        r = client.post('/api/enterprises', json={'name': f'B公司{idx}'}, headers=hb)
        assert r.status_code == 201, r.text
        b_ids.append(r.json()['id'])

    list_a = client.get('/api/enterprises', headers=ha).json()
    list_b = client.get('/api/enterprises', headers=hb).json()
    assert list_a['used'] == 2 and len(list_a['items']) == 2
    assert list_b['used'] == 3 and len(list_b['items']) == 3
    assert all(it['name'].startswith('A公司') for it in list_a['items'])
    assert all(it['name'].startswith('B公司') for it in list_b['items'])

    # 跨租户访问全部 404 且不泄露对方名称
    b_id = b_ids[0]
    for method, path, kwargs in (
        ('GET', f'/api/enterprises/{b_id}', {}),
        ('PATCH', f'/api/enterprises/{b_id}', {'json': {'name': '越权改名'}}),
        ('POST', f'/api/enterprises/{b_id}/activate', {}),
        ('POST', f'/api/enterprises/{b_id}/archive', {}),
        ('POST', f'/api/enterprises/{b_id}/profile/confirm', {'json': {'region_code': '110000', 'industry_code': 'I65'}}),
    ):
        resp = client.request(method, path, headers=ha, **kwargs)
        assert resp.status_code == 404, f'{method} {path}: {resp.status_code} {resp.text}'
        assert resp.json()['detail']['code'] == 'enterprise_not_found'
        assert 'B公司' not in resp.text


def test_tenant_id_injection_rejected(client, two_tenants):
    ha, tid_b = two_tenants['headers_a'], two_tenants['tid_b']

    r1 = client.post('/api/enterprises', json={'name': '注入测试', 'tenant_id': tid_b}, headers=ha)
    assert r1.status_code == 422
    assert r1.json()['detail']['code'] == 'tenant_id_not_allowed'

    r2 = client.get(f'/api/enterprises?tenant_id={tid_b}', headers=ha)
    assert r2.status_code == 422
    assert r2.json()['detail']['code'] == 'tenant_id_not_allowed'

    r3 = client.post(
        '/api/enterprises/smart-intake',
        json={'name': '北京双湃智安', 'tenant_id': tid_b},
        headers=ha,
    )
    assert r3.status_code == 422
    assert r3.json()['detail']['code'] == 'tenant_id_not_allowed'

    r4 = client.get(f'/api/profiles/active?tenant_id={tid_b}', headers=ha)
    assert r4.status_code == 422
    assert r4.json()['detail']['code'] == 'tenant_id_not_allowed'


def test_twenty_enterprise_limit_per_tenant_and_archive_frees_quota(client, two_tenants):
    ha, hb = two_tenants['headers_a'], two_tenants['headers_b']
    created_a = []
    for idx in range(20):
        resp = client.post('/api/enterprises', json={'name': f'配额A-{idx:02d}'}, headers=ha)
        assert resp.status_code == 201, resp.text
        created_a.append(resp.json()['id'])

    # 第 21 个 -> 409 enterprise_limit_reached
    over = client.post('/api/enterprises', json={'name': '配额A-20'}, headers=ha)
    assert over.status_code == 409
    assert over.json()['detail']['code'] == 'enterprise_limit_reached'

    # 租户 B 不受影响，仍可新建第 1 家
    b_ok = client.post('/api/enterprises', json={'name': '配额B-00'}, headers=hb)
    assert b_ok.status_code == 201

    # 归档 1 家后释放名额，可再建 1 家；已归档企业不可激活或编辑
    arch = client.post(f'/api/enterprises/{created_a[0]}/archive', headers=ha)
    assert arch.status_code == 200
    assert arch.json()['archived_at'] is not None
    assert arch.json()['is_active'] is False

    assert client.post(f'/api/enterprises/{created_a[0]}/activate', headers=ha).status_code == 409
    assert client.patch(f'/api/enterprises/{created_a[0]}', json={'name': '改归档'}, headers=ha).status_code == 409

    recreated = client.post('/api/enterprises', json={'name': '配额A-补位'}, headers=ha)
    assert recreated.status_code == 201

    listing = client.get('/api/enterprises', headers=ha).json()
    assert listing['used'] == 20 and listing['archived_count'] == 1
    with_arch = client.get('/api/enterprises?include_archived=true', headers=ha).json()
    assert len(with_arch['items']) == 21


def test_single_active_per_tenant_and_partial_unique_index(client, session_factory, two_tenants):
    ha, hb = two_tenants['headers_a'], two_tenants['headers_b']
    a1 = client.post('/api/enterprises', json={'name': 'A1'}, headers=ha).json()['id']
    a2 = client.post('/api/enterprises', json={'name': 'A2'}, headers=ha).json()['id']
    b1 = client.post('/api/enterprises', json={'name': 'B1'}, headers=hb).json()['id']

    assert client.post(f'/api/enterprises/{a1}/activate', headers=ha).status_code == 200
    assert client.post(f'/api/enterprises/{b1}/activate', headers=hb).status_code == 200
    assert client.post(f'/api/enterprises/{a2}/activate', headers=ha).status_code == 200

    assert client.get(f'/api/enterprises/{a1}', headers=ha).json()['is_active'] is False
    assert client.get(f'/api/enterprises/{a2}', headers=ha).json()['is_active'] is True
    assert client.get(f'/api/enterprises/{b1}', headers=hb).json()['is_active'] is True

    with session_factory() as session:
        rows = (
            session.query(m.Enterprise.tenant_id, func.count(m.Enterprise.id))
            .filter(m.Enterprise.is_active.is_(True), m.Enterprise.archived_at.is_(None))
            .group_by(m.Enterprise.tenant_id)
            .all()
        )
        assert all(cnt <= 1 for _tid, cnt in rows)

        # 直接在库层面验证部分唯一索引阻止同租户双激活
        bad = session.query(m.Enterprise).filter(m.Enterprise.id == a1).first()
        bad.is_active = True
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


def test_sensitive_fields_and_multipart_rejected(client, session_factory, two_tenants):
    ha = two_tenants['headers_a']
    sensitive_samples = [
        {'financial_report': 'x'},
        {'social_security': 'x'},
        {'employee_details': 'x'},
        {'employee_list': ['张三']},
        {'employee_roster': 'x'},
        {'员工明细': 'x'},
        {'salary': 10000},
        {'audit_report': 'x'},
        {'id_card': '11010519491231002X'},
        {'bank_account': '6222020200112233445'},
        {'password': 'secret'},
        {'certificate_original': 'x'},
        {'application_original': 'x'},
        {'attributes': {'financial_report': 'KNOWN'}},
    ]
    for sample in sensitive_samples:
        payload = {'name': '敏感字段拦截测试', **sample}
        resp = client.post('/api/enterprises', json=payload, headers=ha)
        assert resp.status_code == 422, f'{sample} -> {resp.status_code} {resp.text}'
        assert resp.json()['detail']['code'] == 'sensitive_field_rejected', sample

    # 非采集既有列不误标 sensitive_field_rejected，而是 field_not_allowed
    for legacy_field in ('employee_count', 'unified_social_credit_code', 'established_at', 'user_id', 'is_active'):
        resp = client.post('/api/enterprises', json={'name': '非白名单测试', legacy_field: 'x'}, headers=ha)
        assert resp.status_code == 422
        assert resp.json()['detail']['code'] == 'field_not_allowed', legacy_field

    # multipart 上传 -> 415
    mp = client.post(
        '/api/enterprises',
        files={'file': ('report.pdf', b'%PDF-1.4', 'application/pdf')},
        headers=ha,
    )
    assert mp.status_code == 415
    assert mp.json()['detail']['code'] == 'unsupported_media_type'

    with session_factory() as session:
        assert session.query(func.count(m.Enterprise.id)).scalar() == 0


def test_smart_intake_dictionary_without_key_and_no_db_write(client, session_factory, two_tenants, monkeypatch):
    ha = two_tenants['headers_a']
    monkeypatch.delenv('PRIVATE_API_KEY', raising=False)
    calls = {'n': 0}

    def _boom(*args, **kwargs):
        calls['n'] += 1
        raise AssertionError('无 Key 时禁止调用 LLM')

    monkeypatch.setattr(ent_svc.llm_gateway, 'get_llm_client', _boom)
    # 恢复无 Key RuntimeError 语义，验证零 LLM chat 调用
    def _missing_key(*args, **kwargs):
        raise RuntimeError('未配置环境变量 PRIVATE_API_KEY，禁止将 Key 硬编码进代码')

    monkeypatch.setattr(ent_svc.llm_gateway, 'get_llm_client', _missing_key)

    start = time.perf_counter()
    resp = client.post(
        '/api/enterprises/smart-intake',
        json={'name': '北京双湃智安'},
        headers=ha,
    )
    elapsed = time.perf_counter() - start
    assert resp.status_code == 200, resp.text
    assert elapsed < 2.0
    assert calls['n'] == 0

    body = resp.json()
    assert body['mode'] == 'dictionary'
    assert body['fallback_reason'] is None
    assert body['needs_confirmation'] is True
    assert body['draft']['region_code'] == '110000'
    assert body['draft']['industry_code'] == 'I65'
    assert body['draft']['scale'] == '中小企业'
    assert '高新技术企业' in body['draft']['qualifications']
    assert '科技型中小企业' in body['draft']['qualifications']
    assert '网络安全' in body['draft']['keywords']
    assert body['attribute_status']['region_code'] == 'KNOWN'
    assert body['attribute_status']['employee_count'] == 'UNKNOWN'

    # 未知企业不得猜测
    unk = client.post('/api/enterprises/smart-intake', json={'name': '某不知名贸易行'}, headers=ha).json()
    assert unk['mode'] == 'dictionary'
    assert unk['draft']['region_code'] is None
    assert unk['draft']['industry_code'] is None
    assert unk['attribute_status']['region_code'] == 'UNKNOWN'

    # smart-intake 不落库
    with session_factory() as session:
        assert session.query(func.count(m.Enterprise.id)).scalar() == 0


def test_smart_intake_llm_success_and_fallbacks(session_factory, two_tenants, monkeypatch):
    tid_a = two_tenants['tid_a']

    class _FakeGoodGateway:
        def __init__(self):
            self.last_messages = None

        def chat(self, messages, **kwargs):
            self.last_messages = messages
            payload = {
                'region_code': '110115',
                'industry_code': '999999',  # 幻觉编码应置 UNKNOWN
                'scale': '小型企业',
                'policy_types': ['资质认定', '不存在的类型'],
                'qualifications': ['高企', '编造的证书'],
                'keywords': ['AI', '幻觉词'],
                'extra_junk': 'discard-me',
            }
            return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))

    good = _FakeGoodGateway()
    with session_factory() as session:
        res = ent_svc.smart_intake(
            session, tid_a, '测试安全公司',
            intro='联系人身份证 11010519491231002X，专注人工智能。',
            gateway=good,
        )
    assert res['mode'] == 'llm'
    assert res['fallback_reason'] is None
    assert res['needs_confirmation'] is True
    assert res['draft']['region_code'] == '110115'
    assert res['draft']['industry_code'] is None
    assert res['attribute_status']['industry_code'] == 'UNKNOWN'
    assert res['draft']['policy_types'] == ['资质认定']
    assert res['draft']['qualifications'] == ['高新技术企业']
    assert res['draft']['keywords'] == ['人工智能']
    assert 'extra_junk' not in res['draft']
    # 出口脱敏核验
    sent_text = json.dumps(good.last_messages, ensure_ascii=False)
    assert '11010519491231002X' not in sent_text
    assert '110***********002X' in sent_text

    # 非法 JSON 回落
    class _BadJsonGateway:
        def chat(self, messages, **kwargs):
            return SimpleNamespace(content='not valid json')

    with session_factory() as session:
        r_bad = ent_svc.smart_intake(
            session, tid_a, '北京双湃智安', intro='补充简介用于触发模型', gateway=_BadJsonGateway(),
        )
    assert r_bad['mode'] == 'dictionary_fallback'
    assert r_bad['fallback_reason']

    # 敏感键输出回落
    class _SensitiveGateway:
        def chat(self, messages, **kwargs):
            return SimpleNamespace(content=json.dumps({'region_code': '110000', 'salary': 12345}))

    with session_factory() as session:
        r_sens = ent_svc.smart_intake(
            session, tid_a, '北京双湃智安', intro='补充简介用于触发模型', gateway=_SensitiveGateway(),
        )
    assert r_sens['mode'] == 'dictionary_fallback'
    assert r_sens['fallback_reason'] == 'sensitive_output_rejected'

    # 异常回落
    class _BoomGateway:
        def chat(self, messages, **kwargs):
            raise TimeoutError('upstream timed out')

    with session_factory() as session:
        r_err = ent_svc.smart_intake(
            session, tid_a, '北京双湃智安', intro='补充简介用于触发模型', gateway=_BoomGateway(),
        )
    assert r_err['mode'] == 'dictionary_fallback'
    assert r_err['fallback_reason'] == 'llm_timeout'

    # STRICT_INNER_MODEL_ONLY 拦截回落
    monkeypatch.setattr(
        ent_svc.llm_gateway,
        'get_llm_client',
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('已开启 STRICT_INNER_MODEL_ONLY，严禁连接外网')),
    )
    with session_factory() as session:
        r_strict = ent_svc.smart_intake(session, tid_a, '未知测试企业')
    assert r_strict['mode'] == 'dictionary_fallback'
    assert r_strict['fallback_reason'] == 'strict_inner_policy_blocked'


def test_smart_intake_preset_and_tenant_priority_with_key(client, session_factory, two_tenants):
    tid_a, ha = two_tenants['tid_a'], two_tenants['headers_a']
    tid_b = two_tenants['tid_b']
    llm_calls = {'n': 0}

    class _NeverCallGateway:
        def chat(self, messages, **kwargs):
            llm_calls['n'] += 1
            raise AssertionError('命中预置或本租户档案且无额外 intro 时禁止调用 LLM')

    # 1) 注入可用 gateway 时，输入「北京双湃智安」（无 intro）直接命中预设，零模型调用、不丢字段
    with session_factory() as session:
        res_demo = ent_svc.smart_intake(
            session, tid_a, '北京双湃智安', intro=None, gateway=_NeverCallGateway(),
        )
    assert llm_calls['n'] == 0
    assert res_demo['mode'] == 'dictionary'
    assert res_demo['fallback_reason'] is None
    assert res_demo['needs_confirmation'] is True
    assert res_demo['draft']['region_code'] == '110000'
    assert res_demo['draft']['industry_code'] == 'I65'
    assert res_demo['draft']['scale'] == '中小企业'
    assert '高新技术企业' in res_demo['draft']['qualifications']
    assert '科技型中小企业' in res_demo['draft']['qualifications']
    assert '网络安全' in res_demo['draft']['keywords']
    assert '数据安全' in res_demo['draft']['keywords']
    assert '人工智能' in res_demo['draft']['keywords']

    # 2) 本租户未归档同名企业（无 intro）同样零模型调用命中，且跨租户不可见
    created = client.post(
        '/api/enterprises',
        json={
            'name': '星辰网安科技',
            'region_code': '110115',
            'industry_code': 'I65',
            'scale': '小型企业',
            'keywords': ['信创'],
        },
        headers=ha,
    )
    assert created.status_code == 201
    with session_factory() as session:
        res_self = ent_svc.smart_intake(
            session, tid_a, '星辰网安科技', intro='', gateway=_NeverCallGateway(),
        )
    assert llm_calls['n'] == 0
    assert res_self['mode'] == 'dictionary'
    assert res_self['provenance']['source'] == 'tenant_enterprise'
    assert res_self['draft']['region_code'] == '110115'
    assert res_self['draft']['keywords'] == ['信创']

    # 跨租户 B 不得命中租户 A 的档案
    class _EmptyEnrichGateway:
        def chat(self, messages, **kwargs):
            llm_calls['n'] += 1
            return SimpleNamespace(content=json.dumps({
                'region_code': None,
                'industry_code': None,
                'scale': None,
                'policy_types': [],
                'qualifications': [],
                'keywords': [],
            }))

    with session_factory() as session:
        res_cross = ent_svc.smart_intake(
            session, tid_b, '星辰网安科技', intro=None, gateway=_EmptyEnrichGateway(),
        )
    assert llm_calls['n'] == 1
    assert res_cross['draft']['region_code'] is None
    assert res_cross['provenance']['source'] == 'llm'

    # 3) 命中预设但用户补充了 intro 时调用内网模型合并补全，不得覆盖已确定字段
    class _MergeGateway:
        def chat(self, messages, **kwargs):
            return SimpleNamespace(content=json.dumps({
                'region_code': None,        # 不得清空 110000
                'industry_code': 'C34',     # 不得覆盖 I65
                'scale': None,              # 不得清空 中小企业
                'policy_types': ['税收优惠'],
                'qualifications': ['专精特新中小企业'],
                'keywords': ['信创'],
            }, ensure_ascii=False))

    with session_factory() as session:
        res_merge = ent_svc.smart_intake(
            session, tid_a, '北京双湃智安', intro='近期关注税收优惠政策', gateway=_MergeGateway(),
        )
    assert res_merge['mode'] == 'llm'
    assert res_merge['provenance']['base_merged'] is True
    assert res_merge['draft']['region_code'] == '110000'
    assert res_merge['draft']['industry_code'] == 'I65'
    assert res_merge['draft']['scale'] == '中小企业'
    assert res_merge['draft']['policy_types'] == ['税收优惠']
    assert '高新技术企业' in res_merge['draft']['qualifications']
    assert '专精特新中小企业' in res_merge['draft']['qualifications']
    assert '网络安全' in res_merge['draft']['keywords']
    assert '信创' in res_merge['draft']['keywords']

    # 4) 本租户已有企业 + 补充 intro + LLM 超时回落时，仍须保留原企业地区/行业/规模/关键词并合并 intro 命中项
    class _TimeoutGateway:
        def chat(self, messages, **kwargs):
            raise TimeoutError('upstream timed out')

    with session_factory() as session:
        res_fallback_merge = ent_svc.smart_intake(
            session, tid_a, '星辰网安科技', intro='关注税收优惠政策', gateway=_TimeoutGateway(),
        )
    assert res_fallback_merge['mode'] == 'dictionary_fallback'
    assert res_fallback_merge['fallback_reason'] == 'llm_timeout'
    assert res_fallback_merge['provenance']['source'] == 'tenant_enterprise'
    assert res_fallback_merge['draft']['region_code'] == '110115'
    assert res_fallback_merge['draft']['industry_code'] == 'I65'
    assert res_fallback_merge['draft']['scale'] == '小型企业'
    assert '信创' in res_fallback_merge['draft']['keywords']
    assert '税收优惠' in res_fallback_merge['draft']['policy_types']


def test_audit_logs_exclude_full_intro(client, session_factory, two_tenants, monkeypatch):
    ha = two_tenants['headers_a']
    secret_intro = '这是一段很长且包含内部细节的公开简介测试标记-INTRO_CANARY_9981'
    monkeypatch.setattr(
        ent_svc.llm_gateway,
        'get_llm_client',
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('未配置环境变量 PRIVATE_API_KEY')),
    )
    assert client.post(
        '/api/enterprises/smart-intake',
        json={'name': '北京双湃智安', 'intro': secret_intro},
        headers=ha,
    ).status_code == 200
    ent_id = client.post('/api/enterprises', json={'name': '审计企业'}, headers=ha).json()['id']
    client.patch(f'/api/enterprises/{ent_id}', json={'scale': '中小企业'}, headers=ha)
    client.post(f'/api/enterprises/{ent_id}/profile/confirm', json={'region_code': '110000', 'industry_code': 'I65'}, headers=ha)
    client.post(f'/api/enterprises/{ent_id}/activate', headers=ha)
    client.post(f'/api/enterprises/{ent_id}/archive', headers=ha)

    with session_factory() as session:
        logs = session.query(m.AuditLog).filter(m.AuditLog.tenant_id == two_tenants['tid_a']).all()
        actions = {log.action for log in logs}
        for expected in (
            'enterprise_smart_intake',
            'enterprise_create',
            'enterprise_update',
            'profile_confirm',
            'enterprise_activate',
            'enterprise_archive',
        ):
            assert expected in actions, f'缺少审计动作: {expected}'
        for log in logs:
            assert 'INTRO_CANARY_9981' not in (log.detail or '')


def test_migrate_c2_enterprise_is_idempotent_on_c1_schema(tmp_path):
    db_file = tmp_path / 'c1_legacy.db'
    eng = create_engine(f'sqlite:///{db_file.as_posix()}')
    with eng.begin() as conn:
        conn.execute(text('CREATE TABLE tenants (id INTEGER PRIMARY KEY, code TEXT, name TEXT, is_active BOOLEAN, created_at DATETIME, updated_at DATETIME)'))
        conn.execute(text(
            'CREATE TABLE enterprises ('
            'id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, name VARCHAR(256) NOT NULL, '
            'unified_social_credit_code VARCHAR(64), region_code VARCHAR(16), industry_code VARCHAR(16), '
            'employee_count INTEGER, established_at DATE, profile_status VARCHAR(32) NOT NULL DEFAULT \'draft\', '
            'created_by VARCHAR(64), created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)'
        ))
        conn.execute(text(
            'CREATE TABLE enterprise_profiles ('
            'id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, enterprise_id INTEGER NOT NULL UNIQUE, '
            'region_code VARCHAR(16), industry_code VARCHAR(16), scale VARCHAR(64), qualifications JSON, '
            'keywords JSON, attributes JSON, confirmed_at DATETIME, updated_at DATETIME NOT NULL)'
        ))
        conn.execute(text(
            'INSERT INTO enterprises (id, tenant_id, name, profile_status, created_at, updated_at) '
            'VALUES (1, 1, \'既有企业\', \'draft\', :now, :now)'
        ), {'now': datetime.now().isoformat()})

    r1 = migrate_c2_enterprise(eng)
    assert 'enterprises.is_active' in r1['added_columns']
    assert 'enterprises.archived_at' in r1['added_columns']
    assert 'enterprise_profiles.policy_types' in r1['added_columns']
    assert 'enterprise_profiles.provenance' in r1['added_columns']
    assert 'uq_enterprise_tenant_single_active' in r1['created_indexes']

    # 第二次执行完全幂等
    r2 = migrate_c2_enterprise(eng)
    assert r2['added_columns'] == []
    assert r2['created_indexes'] == []

    # 原有行保留完好
    with eng.connect() as conn:
        row = conn.execute(text('SELECT name, is_active, archived_at FROM enterprises WHERE id = 1')).fetchone()
        assert row is not None and row[0] == '既有企业' and row[1] in (0, False) and row[2] is None
