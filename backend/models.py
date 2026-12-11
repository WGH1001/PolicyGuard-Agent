# -*- coding: utf-8 -*-
"""策衡（PolicyGuard）v0 基座 ORM：租户 / 用户 / 审计 / 用户级模型配置。

C0 只保留基座四表；政策库、画像、匹配、解读、台账、日历等业务表在 C1 起新增。
原合同审查业务表已从本仓移除，原实现见独立仓库 Contract-Review-Agent。
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from sqlalchemy import (Boolean, Column, DateTime, ForeignKey, Integer, String,
                        Text, create_engine, event)
from sqlalchemy.orm import DeclarativeBase, relationship


class Base(DeclarativeBase):
    pass


class Tenant(Base):
    """租户/客户：政策库全局共享，企业画像/匹配/台账/问答按租户隔离。"""
    __tablename__ = 'tenants'

    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(String(64), nullable=False, unique=True)
    name = Column(String(128), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)

    users = relationship('User', back_populates='tenant')


class User(Base):
    """用户：三角色 admin（系统管理员）/ reviewer（审核用户）/ reader（普通用户）。"""
    __tablename__ = 'users'

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(64), nullable=False, unique=True)
    display_name = Column(String(128), nullable=False)
    role = Column(String(16), nullable=False)  # admin | reviewer | reader
    tenant_id = Column(Integer, ForeignKey('tenants.id'), nullable=False)
    password_hash = Column(String(128), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    token_version = Column(Integer, nullable=False, default=1)
    last_login_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)

    tenant = relationship('Tenant', back_populates='users')


class AuditLog(Base):
    """安全审计日志：登录/导入/解读发布/复核/模型配置/导出。"""
    __tablename__ = 'audit_logs'

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_name = Column(String(64), nullable=False)
    role = Column(String(16), nullable=False)
    tenant_id = Column(Integer, ForeignKey('tenants.id'), nullable=True)
    action = Column(String(64), nullable=False)
    target = Column(String(256), nullable=True)
    detail = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)


class UserModelConfig(Base):
    """用户级模型覆盖（可选）；系统默认仍由 config/models.yaml + env 决定。"""
    __tablename__ = 'user_model_configs'

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, unique=True, index=True)
    provider_name = Column(String(64), nullable=False, default='自定义服务商')
    base_url = Column(String(256), nullable=False)
    api_key_cipher = Column(Text, nullable=False)
    model_flash = Column(String(128), nullable=False)
    model_flagship = Column(String(128), nullable=False)
    supports_reasoning_effort = Column(Boolean, nullable=False, default=False)
    enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=False, default=datetime.now,
                        onupdate=datetime.now)

    user = relationship('User')


def get_default_database_url() -> str:
    """优先 DATABASE_URL；否则本地 SQLite（data/policyguard.db），仅开发用。"""
    env_url = os.environ.get('DATABASE_URL')
    if env_url and env_url.strip():
        return env_url.strip()
    db_file = Path(__file__).resolve().parent.parent / 'data' / 'policyguard.db'
    db_file.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{db_file.as_posix()}"


def apply_sqlite_pragmas(engine) -> None:
    """SQLite 连接级 PRAGMA：WAL + 外键；PG 方言直接跳过。"""
    if engine is None or getattr(engine.dialect, 'name', '') != 'sqlite':
        return

    @event.listens_for(engine, 'connect')
    def _set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute('PRAGMA journal_mode=WAL')
        cursor.execute('PRAGMA foreign_keys=ON')
        cursor.close()
