# -*- coding: utf-8 -*-
"""C2 当前租户激活画像路由。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request

from backend import auth as auth_mod
from backend.services import profile as profile_svc


def create_profiles_router(session_factory) -> APIRouter:
    """构建 /api/profiles 路由（依赖注入 session_factory）。"""
    router = APIRouter(prefix='/api/profiles', tags=['profiles'])

    @router.get('/active')
    def get_active_profile(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        for qk in request.query_params.keys():
            if str(qk).strip().lower() == 'tenant_id':
                raise HTTPException(
                    status_code=422,
                    detail={
                        'code': 'tenant_id_not_allowed',
                        'message': '不允许在查询参数中传入 tenant_id，租户身份由登录凭据决定',
                    },
                )
        actor = auth_mod.require_user(user_payload)
        tid = actor.get('tenant_id')
        if tid is None:
            raise HTTPException(
                status_code=401,
                detail={'code': 'tenant_missing', 'message': '登录凭据缺少租户信息'},
            )
        with session_factory() as session:
            active = profile_svc.get_active_profile(session, int(tid))
            if active is None:
                raise HTTPException(
                    status_code=404,
                    detail={'code': 'no_active_enterprise', 'message': '当前租户尚未激活任何企业画像'},
                )
            return active

    return router
