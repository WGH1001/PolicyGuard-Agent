# -*- coding: utf-8 -*-
"""C8.5b · 全站联合搜索与确定性排序路由（拦截 tenant_id 查询注入）。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request

from backend import auth as auth_mod
from backend.schemas import SearchResponseOut
from backend.services.enterprise import EnterpriseServiceError
from backend.services.search import search_all


def create_search_router(session_factory) -> APIRouter:
    router = APIRouter(prefix='/api', tags=['search'])

    @router.get('/search', response_model=SearchResponseOut)
    def global_search(
        request: Request,
        q: Optional[str] = None,
        category: str = 'all',
        policy_status: Optional[str] = None,
        sort_by: str = 'relevance',
        page: int = 1,
        page_size: int = 20,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        if 'tenant_id' in request.query_params:
            raise HTTPException(
                status_code=422,
                detail={'code': 'tenant_id_not_allowed', 'message': '不允许通过查询参数传入 tenant_id'},
            )
        user = auth_mod.require_user(user_payload)
        if user.get('tenant_id') is None:
            raise HTTPException(status_code=403, detail={'code': 'tenant_missing', 'message': '缺少租户上下文'})
        session = session_factory()
        try:
            return search_all(
                session,
                int(user['tenant_id']),
                q=q,
                category=category,
                policy_status=policy_status,
                sort_by=sort_by,
                page=page,
                page_size=page_size,
            )
        except EnterpriseServiceError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={'code': exc.code, 'message': exc.message},
            ) from exc
        finally:
            session.close()

    return router
