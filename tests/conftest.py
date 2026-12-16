# -*- coding: utf-8 -*-
"""C0 基座测试夹具：临时 SQLite + 三角色账号 + FastAPI TestClient。"""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault('DEBUG', '1')
os.environ.setdefault('AUTH_SECRET', 'c0-test-auth-secret-not-for-production')
os.environ.setdefault('STRICT_INNER_MODEL_ONLY', 'true')
os.environ.setdefault('INNER_MODEL_ALLOWED_HOSTS', '10.0.2.81')
os.environ.setdefault('MODEL_ENV', 'prod')
os.environ.setdefault('POLICYGUARD_ADMIN_PASSWORD', 'AdminPass123!')
os.environ.setdefault('POLICYGUARD_REVIEWER_PASSWORD', 'ReviewPass123!')
os.environ.setdefault('POLICYGUARD_READER_PASSWORD', 'ReaderPass123!')
# C8.5a / C9.6b 测试环境隔离：强制关闭环境级验证码/协议要求及后台定时巡检
os.environ['LOGIN_CAPTCHA_REQUIRED'] = '0'
os.environ['LOGIN_AGREEMENT_REQUIRED'] = '0'
os.environ['DISCOVERY_SCHEDULE_ENABLED'] = '0'
os.environ.pop('REDIS_URL', None)


@pytest.fixture(autouse=True)
def _reset_captcha_state_fixture():
    from core.platform_security import reset_captcha_state

    reset_captcha_state()
    yield
    reset_captcha_state()


@pytest.fixture()
def engine(tmp_path):
    from backend.database import get_engine, init_db

    db_path = tmp_path / 'policyguard-test.db'
    eng = get_engine(f'sqlite:///{db_path.as_posix()}')
    init_db(eng)
    return eng


@pytest.fixture()
def session_factory(engine):
    from backend.database import get_session_factory

    return get_session_factory(engine)


@pytest.fixture()
def client(session_factory):
    from fastapi.testclient import TestClient

    from backend.main import create_app

    app = create_app(session_factory=session_factory, auto_init_db=False)
    with TestClient(app) as test_client:
        yield test_client


def _login(client, username: str, password: str) -> str:
    response = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert response.status_code == 200, response.text
    return response.json()['token']


@pytest.fixture()
def admin_token(client):
    return _login(client, 'admin', 'AdminPass123!')


@pytest.fixture()
def reviewer_token(client):
    return _login(client, 'reviewer', 'ReviewPass123!')


@pytest.fixture()
def reader_token(client):
    return _login(client, 'reader', 'ReaderPass123!')


@pytest.fixture()
def auth_headers():
    def _headers(token: str) -> dict:
        return {'Authorization': f'Bearer {token}'}

    return _headers
