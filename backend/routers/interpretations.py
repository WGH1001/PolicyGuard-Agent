# -*- coding: utf-8 -*-
"""C5 · 政策详情与五段式解读路由（读写彻底分离）。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from backend import auth as auth_mod
from backend.schemas import InterpretationResponseOut, PolicyDetailOut
from backend.services import interpretation as interp_svc
from backend.services.enterprise import EnterpriseServiceError


def _http_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={'code': code, 'message': message})


def _assert_no_query_tenant_id(request: Request) -> None:
    for qk in request.query_params.keys():
        if str(qk).strip().lower() == 'tenant_id':
            raise _http_error(
                422, 'tenant_id_not_allowed',
                '不允许在查询参数中传入 tenant_id，租户身份由登录凭据决定',
            )


def _require_tenant_actor(user_payload: Optional[dict]) -> tuple[dict, int]:
    actor = auth_mod.require_user(user_payload)
    tid = actor.get('tenant_id')
    if tid is None:
        raise _http_error(401, 'tenant_missing', '登录凭据缺少租户信息')
    return actor, int(tid)


def create_interpretations_router(session_factory) -> APIRouter:
    """构建 /api/policies/{policy_id}* 路由。"""
    router = APIRouter(prefix='/api/policies', tags=['policies-interpretation'])

    @router.get('/{policy_id}', response_model=PolicyDetailOut)
    def get_policy_detail(
        policy_id: str,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        auth_mod.require_user(user_payload)
        with session_factory() as session:
            try:
                return interp_svc.get_policy_detail(session, policy_id)
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.get('/{policy_id}/interpretation', response_model=InterpretationResponseOut)
    def get_interpretation(
        policy_id: str,
        request: Request,
        profile_id: Optional[int] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                return interp_svc.get_interpretation(
                    session, tid, policy_id, profile_id=profile_id,
                )
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/{policy_id}/interpretation/generate', response_model=InterpretationResponseOut)
    async def generate_interpretation(
        policy_id: str,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)

        profile_id: Optional[int] = None
        raw_bytes = await request.body()
        if raw_bytes.strip():
            content_type = (request.headers.get('content-type') or '').lower()
            if not content_type.startswith('application/json'):
                raise _http_error(415, 'unsupported_media_type', '仅接受 application/json 请求体')
            try:
                parsed = await request.json()
            except Exception as exc:
                raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
            if not isinstance(parsed, dict):
                raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
            if any(str(k).strip().lower() == 'tenant_id' for k in parsed.keys()):
                raise _http_error(
                    422, 'tenant_id_not_allowed',
                    '不允许在请求体中传入 tenant_id，租户身份由登录凭据决定',
                )
            raw_pid = parsed.get('profile_id')
            if raw_pid is not None and str(raw_pid).strip() != '':
                try:
                    profile_id = int(raw_pid)
                except (TypeError, ValueError) as exc:
                    raise _http_error(422, 'invalid_profile_id', '画像参数必须为整数') from exc

        def _run_generate() -> dict:
            with session_factory() as session:
                try:
                    result = interp_svc.generate_interpretation(
                        session, tid, policy_id, profile_id=profile_id, actor=actor,
                    )
                    session.commit()
                    return result
                except EnterpriseServiceError as exc:
                    session.rollback()
                    raise _http_error(exc.status_code, exc.code, exc.message) from exc

        return await run_in_threadpool(_run_generate)

    return router
