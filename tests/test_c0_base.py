# -*- coding: utf-8 -*-
"""C0 基座验收：健康检查、三角色登录、租户/用户管理、改密、审计、内网模型锁。"""
import os

import pytest

from backend.version import APP_VERSION


def test_health_and_manifest(client):
    health = client.get('/api/health')
    assert health.status_code == 200
    body = health.json()
    assert body['status'] == 'ok'
    assert body['service'] == 'policyguard-agent'
    assert body['version'] == APP_VERSION

    manifest = client.get('/api/agent/manifest')
    assert manifest.status_code == 200
    data = manifest.json()
    assert data['name'] == '策衡（PolicyGuard）'
    assert 'policy_match' in data['capabilities']
    assert data['endpoints']['sso'] == '/api/auth/sso'


def test_health_ready_reports_database(client):
    response = client.get('/api/health/ready')
    assert response.status_code == 200
    body = response.json()
    assert body['status'] == 'ready'
    assert body['checks']['database'] == 'ok'
    assert body['checks']['redis'] == 'in_memory'


def test_three_role_login(client, admin_token, reviewer_token, reader_token):
    assert admin_token and reviewer_token and reader_token

    admin_me = client.get('/api/auth/me', headers={'Authorization': f'Bearer {admin_token}'})
    assert admin_me.status_code == 200
    assert admin_me.json()['role'] == 'admin'
    assert admin_me.json()['tenant_name'] == '策衡演示租户'

    reviewer_me = client.get('/api/auth/me', headers={'Authorization': f'Bearer {reviewer_token}'})
    assert reviewer_me.json()['role'] == 'reviewer'

    reader_me = client.get('/api/auth/me', headers={'Authorization': f'Bearer {reader_token}'})
    assert reader_me.json()['role'] == 'reader'


def test_login_rejects_wrong_password_and_unknown_user(client):
    wrong = client.post('/api/auth/login', json={'username': 'admin', 'password': 'wrong'})
    assert wrong.status_code == 401

    unknown = client.post('/api/auth/login', json={'username': 'nobody', 'password': 'x'})
    assert unknown.status_code == 404


def test_admin_manages_tenants_and_users(client, admin_token, auth_headers):
    headers = auth_headers(admin_token)

    created_tenant = client.post(
        '/api/auth/tenants',
        json={'name': '测试租户A', 'code': 'tenant_a'},
        headers=headers,
    )
    assert created_tenant.status_code == 200, created_tenant.text
    tenant = created_tenant.json()
    assert tenant['code'] == 'tenant_a'

    created_user = client.post(
        '/api/auth/users',
        json={
            'username': 'reviewer_a',
            'display_name': '测试审核员',
            'password': 'ReviewerA123!',
            'role': 'reviewer',
            'tenant_id': tenant['id'],
        },
        headers=headers,
    )
    assert created_user.status_code == 200, created_user.text
    assert created_user.json()['role'] == 'reviewer'
    assert created_user.json()['tenant_name'] == '测试租户A'

    login = client.post(
        '/api/auth/login',
        json={'username': 'reviewer_a', 'password': 'ReviewerA123!'},
    )
    assert login.status_code == 200
    assert login.json()['user']['tenant_id'] == tenant['id']

    users = client.get('/api/auth/users', headers=headers)
    assert users.status_code == 200
    assert any(row['username'] == 'reviewer_a' for row in users.json())


def test_reader_cannot_manage_users_or_tenants(client, reader_token, auth_headers):
    headers = auth_headers(reader_token)
    assert client.get('/api/auth/users', headers=headers).status_code == 403
    assert client.get('/api/auth/tenants', headers=headers).status_code == 403


def test_change_password_invalidates_old_token(client, reader_token, auth_headers):
    old_headers = auth_headers(reader_token)
    changed = client.post(
        '/api/auth/password',
        json={'old_password': 'ReaderPass123!', 'new_password': 'ReaderPass456!'},
        headers=old_headers,
    )
    assert changed.status_code == 200, changed.text
    new_token = changed.json()['token']
    assert new_token

    # 旧 token 的 token_version 已失效
    assert client.get('/api/auth/me', headers=old_headers).status_code == 401
    assert client.get('/api/auth/me', headers=auth_headers(new_token)).status_code == 200

    # 恢复密码，避免影响其他用例（夹具按函数建库，本行仅为显式验证新密码可登录）
    relogin = client.post(
        '/api/auth/login',
        json={'username': 'reader', 'password': 'ReaderPass456!'},
    )
    assert relogin.status_code == 200


def test_audit_log_records_login_and_admin_actions(client, admin_token, auth_headers):
    headers = auth_headers(admin_token)
    client.post('/api/auth/tenants', json={'name': '审计租户', 'code': 'audit_t'}, headers=headers)

    response = client.get('/api/audit/logs', headers=headers, params={'page_size': 100})
    assert response.status_code == 200
    body = response.json()
    actions = [item['action'] for item in body['items']]
    assert 'login' in actions
    assert 'admin_create_tenant' in actions


def test_removed_contract_business_routes_are_absent(client, admin_token, auth_headers):
    headers = auth_headers(admin_token)
    for path in ('/api/tasks', '/api/dashboard/stats', '/api/rules', '/api/projects'):
        assert client.get(path, headers=headers).status_code == 404


def test_model_config_strict_inner_lock(client, reader_token, auth_headers):
    headers = auth_headers(reader_token)
    public = client.put(
        '/api/model-config/my',
        json={
            'provider_name': '外网模型',
            'base_url': 'https://api.deepseek.com',
            'api_key': 'sk-test',
            'model_flash': 'deepseek-chat',
            'model_flagship': 'deepseek-chat',
            'supports_reasoning_effort': False,
            'enabled': True,
        },
        headers=headers,
    )
    assert public.status_code == 422
    assert '内网' in public.json()['detail']

    import yaml
    from core import llm_gateway

    with open(llm_gateway.CONFIG_PATH, 'r', encoding='utf-8') as f:
        prod_cfg = yaml.safe_load(f)['envs']['prod']

    inner_ok = client.put(
        '/api/model-config/my',
        json={
            'provider_name': '公司内网网关',
            'base_url': prod_cfg['base_url'],
            'api_key': 'inner-test-key',
            'model_flash': prod_cfg['models']['flash'],
            'model_flagship': prod_cfg['models']['flagship'],
            'supports_reasoning_effort': True,
            'enabled': True,
        },
        headers=headers,
    )
    assert inner_ok.status_code == 200, inner_ok.text
    assert inner_ok.json()['configured'] is True
    assert inner_ok.json()['base_url'] == prod_cfg['base_url']


def test_inner_model_url_allowlist(monkeypatch):
    from core import llm_gateway

    assert llm_gateway.is_inner_model_url_allowed('http://10.0.2.81:3000/v1') is True
    assert llm_gateway.is_inner_model_url_allowed('https://api.deepseek.com') is False
    assert llm_gateway.is_inner_model_url_allowed('http://127.0.0.1:8000/v1') is False

    monkeypatch.setenv('INNER_MODEL_ALLOWED_HOSTS', '10.0.2.81')
    assert llm_gateway.is_inner_model_url_allowed('http://10.0.2.81:3000/v1') is True
    assert llm_gateway.is_inner_model_url_allowed('http://10.0.2.82:3000/v1') is False


def test_gateway_env_switch_and_strict_reject(monkeypatch):
    import yaml
    from core import llm_gateway

    with open(llm_gateway.CONFIG_PATH, 'r', encoding='utf-8') as f:
        models_cfg = yaml.safe_load(f)
    expected_flagship = models_cfg['envs']['prod']['models']['flagship']
    expected_base_url = models_cfg['envs']['prod']['base_url']
    expected_timeout = float(models_cfg['envs']['prod']['timeout'])

    monkeypatch.setenv('PRIVATE_API_KEY', 'test-key')
    monkeypatch.setenv('MODEL_ENV', 'prod')
    monkeypatch.setenv('STRICT_INNER_MODEL_ONLY', 'true')
    client = llm_gateway.get_llm_client()
    assert client.base_url == expected_base_url
    assert client.models['flagship'] == expected_flagship
    assert client.timeout == expected_timeout
    assert client.chat_options.get('reasoning_effort') == 'low'

    with pytest.raises(RuntimeError):
        llm_gateway.get_llm_client('demo')


def test_privacy_sanitizer_masks_id_card_and_bank_account():
    from core.privacy_sanitizer import sanitize_text

    text = '法定代表人身份证 11010519491231002X，开户行：中国工商银行，账号：6222020200112233445'
    cleaned, stats = sanitize_text(text)
    assert '11010519491231002X' not in cleaned
    assert '6222020200112233445' not in cleaned
    assert stats['id_masked'] == 1
    assert stats['bank_masked'] == 1
    assert '110***********002X' in cleaned


def test_ui_config_has_no_demo_accounts(client):
    response = client.get('/api/config/ui')
    assert response.status_code == 200
    assert response.json() == {
        'show_demo_login': False,
        'show_roadmap': False,
        'demo_accounts': [],
    }


def test_startup_rejects_default_secret_in_production(monkeypatch):
    import backend.auth as auth_mod

    monkeypatch.setenv('DEBUG', '0')
    monkeypatch.delenv('AUTH_SECRET', raising=False)
    monkeypatch.setattr(auth_mod, '_SECRET', '')
    with pytest.raises(RuntimeError):
        auth_mod.get_auth_secret()
