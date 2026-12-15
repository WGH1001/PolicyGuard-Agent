# -*- coding: utf-8 -*-
"""C7 · 关注台账、变更追踪与条款级新旧版本对比路由（F8/F9）。

路由顺序约束：
- GET /api/watchlist/changes 必须注册在任何 /api/watchlist/{item_id}* 之前；
- GET /api/policies/{policy_id}/diff 独立路径，与 C5 /api/policies/{policy_id} 互不冲突。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request

from backend import auth as auth_mod
from backend.schemas import (
    PolicyDiffOut,
    WatchlistChangesListOut,
    WatchlistClaimIn,
    WatchlistDeleteOut,
    WatchlistHistoryOut,
    WatchlistItemOut,
    WatchlistListOut,
    WatchlistUpdateIn,
)
from backend.services import watchlist as wl_svc
from backend.services.calendar import parse_iso_date
from backend.services.enterprise import EnterpriseServiceError
from core.clause_diff import ClauseDiffError, compute_clause_diff


def _http_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={'code': code, 'message': message})


def _assert_no_query_tenant_id(request: Request) -> None:
    for qk in request.query_params.keys():
        if str(qk).strip().lower() == 'tenant_id':
            raise _http_error(
                422, 'tenant_id_not_allowed',
                '不允许在查询参数中传入 tenant_id，租户身份由登录凭据决定',
            )


def _assert_no_body_tenant_id(raw: dict) -> None:
    if any(str(k).strip().lower() == 'tenant_id' for k in raw.keys()):
        raise _http_error(
            422, 'tenant_id_not_allowed',
            '不允许在请求体中传入 tenant_id，租户身份由登录凭据决定',
        )


def _require_tenant_actor(user_payload: Optional[dict]) -> tuple[dict, int]:
    actor = auth_mod.require_user(user_payload)
    tid = actor.get('tenant_id')
    if tid is None:
        raise _http_error(401, 'tenant_missing', '登录凭据缺少租户信息')
    return actor, int(tid)


def create_watchlist_router(session_factory) -> APIRouter:
    """构建 /api/watchlist* 与 /api/policies/{policy_id}/diff 路由。"""
    router = APIRouter(tags=['watchlist'])

    @router.get('/api/watchlist', response_model=WatchlistListOut)
    def list_watchlist(
        request: Request,
        status: Optional[str] = None,
        keyword: Optional[str] = None,
        profile_id: Optional[int] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                return wl_svc.list_watchlist_items(
                    session, tid, status=status, keyword=keyword, profile_id=profile_id,
                )
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    # 必须注册在所有 /api/watchlist/{item_id} 路由之前
    @router.get('/api/watchlist/changes', response_model=WatchlistChangesListOut)
    def list_watchlist_changes(
        request: Request,
        profile_id: Optional[int] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                return wl_svc.list_watchlist_changes(session, tid, profile_id=profile_id)
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/api/watchlist', response_model=WatchlistItemOut, status_code=201)
    async def claim_watchlist(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        try:
            raw = await request.json()
        except Exception as exc:
            raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
        if not isinstance(raw, dict):
            raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
        _assert_no_body_tenant_id(raw)
        try:
            body = WatchlistClaimIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '认领参数格式不合法') from exc

        with session_factory() as session:
            try:
                target_dt = parse_iso_date(body.target_deadline, 'target_deadline')
                result = wl_svc.claim_watchlist_item(
                    session,
                    tid,
                    policy_id=body.policy_id,
                    owner=body.owner,
                    target_deadline=target_dt,
                    note=body.note,
                    profile_id=body.profile_id,
                    actor=actor,
                )
                session.commit()
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.get('/api/watchlist/{item_id}/history', response_model=WatchlistHistoryOut)
    def get_watchlist_history(
        item_id: int,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                return wl_svc.get_watchlist_history(session, tid, item_id)
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.patch('/api/watchlist/{item_id}', response_model=WatchlistItemOut)
    async def update_watchlist(
        item_id: int,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        try:
            raw = await request.json()
        except Exception as exc:
            raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
        if not isinstance(raw, dict):
            raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
        _assert_no_body_tenant_id(raw)
        try:
            body = WatchlistUpdateIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '台账更新参数格式不合法') from exc

        with session_factory() as session:
            try:
                has_td = 'target_deadline' in raw
                target_dt = parse_iso_date(body.target_deadline, 'target_deadline') if has_td else None
                result = wl_svc.update_watchlist_item(
                    session,
                    tid,
                    item_id,
                    owner=body.owner,
                    has_owner='owner' in raw,
                    target_deadline=target_dt,
                    has_target_deadline=has_td,
                    note=body.note,
                    has_note='note' in raw,
                    status=body.status,
                    acknowledge_change=body.acknowledge_change,
                    actor=actor,
                )
                session.commit()
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.delete('/api/watchlist/{item_id}', response_model=WatchlistDeleteOut)
    def delete_watchlist(
        item_id: int,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                result = wl_svc.delete_watchlist_item(session, tid, item_id, actor=actor)
                session.commit()
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.get('/api/policies/{policy_id}/diff', response_model=PolicyDiffOut)
    def get_policy_diff(
        policy_id: str,
        request: Request,
        compare_to: Optional[str] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, _tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                return compute_clause_diff(session, policy_id, compare_to=compare_to)
            except ClauseDiffError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    return router
