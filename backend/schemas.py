# -*- coding: utf-8 -*-
"""策衡（PolicyGuard）v0 基座 Pydantic 契约：租户 / 用户 / 审计。

C0 只保留登录、用户/部门管理、审计查询所需模型；业务契约在 C1 起新增。
"""
from typing import Optional

from pydantic import BaseModel, Field


class AuditLogOut(BaseModel):
    """审计日志行（GET /api/audit/logs）。"""
    id: int
    user_name: str
    role: str
    tenant_id: Optional[int] = None
    action: str
    target: Optional[str] = None
    detail: Optional[str] = None
    created_at: Optional[str] = None


class TenantOptionOut(BaseModel):
    """登录后全站下拉选项使用的精简租户视图。"""
    id: int
    code: str
    name: str
    label: str


class TenantOut(BaseModel):
    """管理员租户管理台账项。"""
    id: int
    code: str
    name: str
    is_active: bool = True
    user_count: int = 0
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class TenantCreateRequest(BaseModel):
    """POST /api/auth/tenants 新建租户请求体。"""
    name: str = Field(min_length=1, max_length=128)
    code: Optional[str] = Field(default=None, max_length=64)


class TenantUpdateRequest(BaseModel):
    """PATCH /api/auth/tenants/{tenant_id} 编辑/启停租户请求体。"""
    name: Optional[str] = Field(default=None, max_length=128)
    is_active: Optional[bool] = None


class AdminUserOut(BaseModel):
    """管理员账号台账项（绝不返回 password_hash）。"""
    id: int
    username: str
    display_name: str
    role: str
    tenant_id: int
    tenant_name: str = ''
    is_active: bool = True
    last_login_at: Optional[str] = None
    created_at: Optional[str] = None


class AdminUserCreateRequest(BaseModel):
    """POST /api/auth/users 新建账号请求体。"""
    username: str = Field(min_length=1, max_length=64)
    display_name: str = Field(default='', max_length=128)
    password: str = Field(min_length=1, max_length=128)
    role: str = 'reader'
    tenant_id: int


class AdminUserUpdateRequest(BaseModel):
    """PATCH /api/auth/users/{user_id} 编辑账号请求体。"""
    display_name: Optional[str] = Field(default=None, max_length=128)
    role: Optional[str] = None
    tenant_id: Optional[int] = None
    is_active: Optional[bool] = None


class AdminUserResetPasswordRequest(BaseModel):
    """POST /api/auth/users/{user_id}/reset-password 管理员重置密码请求体。"""
    new_password: str = Field(min_length=1, max_length=128)
