# -*- coding: utf-8 -*-
"""策衡（PolicyGuard）v0 数据库基础设施：Engine / SessionLocal / 建表 / 最小种子。

C0 只建基座四表（tenants/users/audit_logs/user_model_configs）；
政策库、画像、匹配、解读、台账、日历等业务表在 C1 起新增。
"""
from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.models import (AuditLog, Base, Tenant, User, UserModelConfig,
                            apply_sqlite_pragmas, get_default_database_url)

__all__ = [
    'get_engine', 'get_session_factory', 'create_schema', 'init_db', 'seed_demo_data',
    'Base', 'Tenant', 'User', 'AuditLog', 'UserModelConfig',
]

SEED_TENANT = {'code': 'policyguard', 'name': '策衡演示租户'}
SEED_USERS = [
    {'username': 'admin', 'display_name': '系统管理员', 'role': 'admin',
     'password_env': 'POLICYGUARD_ADMIN_PASSWORD'},
    {'username': 'reviewer', 'display_name': '审核用户', 'role': 'reviewer',
     'password_env': 'POLICYGUARD_REVIEWER_PASSWORD'},
    {'username': 'reader', 'display_name': '普通用户', 'role': 'reader',
     'password_env': 'POLICYGUARD_READER_PASSWORD'},
]
DEV_PASSWORD = 'policyguard-dev-password'


def get_engine(database_url: str = None):
    """构建 SQLAlchemy Engine；默认 DATABASE_URL，否则本地 SQLite。"""
    resolved_url = (
        database_url.strip()
        if isinstance(database_url, str) and database_url.strip()
        else get_default_database_url()
    )
    if resolved_url.startswith('sqlite'):
        if resolved_url.startswith('sqlite:///') and ':memory:' not in resolved_url:
            file_part = resolved_url[len('sqlite:///'):].split('?')[0]
            if file_part:
                Path(file_part).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(
            resolved_url,
            connect_args={'check_same_thread': False},
            echo=False,
        )
        apply_sqlite_pragmas(engine)
        return engine

    if resolved_url.startswith('postgresql'):
        return create_engine(
            resolved_url,
            echo=False,
            pool_pre_ping=True,
            pool_recycle=3600,
        )

    return create_engine(resolved_url, echo=False)


def get_session_factory(engine=None):
    """返回 sessionmaker；expire_on_commit=False，兼容后台线程读属性。"""
    if engine is None:
        engine = get_engine()
    return sessionmaker(bind=engine, expire_on_commit=False)


def _password_for(env_name: str) -> str:
    raw = os.environ.get(env_name, '').strip()
    return raw or DEV_PASSWORD


def seed_demo_data(session) -> dict:
    """幂等写入一个演示租户 + admin/reviewer/reader 三角色账号。

    生产部署时通过 POLICYGUARD_*_PASSWORD 注入强密码；本地缺省使用开发密码，
    C8.5 会补账密复杂度/验证码/协议。返回本次实际新建行数。
    """
    from backend.auth import hash_password

    counts = {'tenants': 0, 'users': 0}
    tenant = session.query(Tenant).filter_by(code=SEED_TENANT['code']).first()
    if tenant is None:
        tenant = Tenant(
            code=SEED_TENANT['code'],
            name=SEED_TENANT['name'],
            is_active=True,
        )
        session.add(tenant)
        session.flush()
        counts['tenants'] += 1

    for spec in SEED_USERS:
        existing = session.query(User).filter_by(username=spec['username']).first()
        if existing is not None:
            continue
        session.add(User(
            username=spec['username'],
            display_name=spec['display_name'],
            role=spec['role'],
            tenant_id=tenant.id,
            password_hash=hash_password(_password_for(spec['password_env'])),
            is_active=True,
            token_version=1,
        ))
        counts['users'] += 1
    return counts


def create_schema(engine=None):
    """只建表、不写种子；数据导入/生产初始化使用。"""
    engine = engine or get_engine()
    Base.metadata.create_all(engine)
    return engine


def init_db(engine=None) -> None:
    """建表 + 幂等种子；供 FastAPI lifespan 与测试调用。"""
    engine = create_schema(engine)
    SessionLocal = get_session_factory(engine)
    with SessionLocal() as session:
        seed_demo_data(session)
        session.commit()
