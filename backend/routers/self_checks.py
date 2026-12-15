# -*- coding: utf-8 -*-
"""C6 · 适用条件自评清单路由（E1，100% 确定性 0-Token）。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request

from backend import auth as auth_mod
from backend.schemas import SelfCheckResponseOut, SelfCheckSubmitIn
from backend.services import self_check as sc_svc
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


def create_self_checks_router(session_factory) -> APIRouter:
    """构建 /api/policies/{policy_id}/self-check 路由。"""
    router = APIRouter(prefix='/api/policies', tags=['self-check'])

    @router.get('/{policy_id}/self-check', response_model=SelfCheckResponseOut)
    def get_self_check(
        policy_id: str,
        request: Request,
        profile_id: Optional[int] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                return sc_svc.get_self_check(session, tid, policy_id, profile_id=profile_id)
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/{policy_id}/self-check', response_model=SelfCheckResponseOut)
    async def submit_self_check(
        policy_id: str,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)

        try:
            raw_body = await request.json()
        except Exception as exc:
            raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
        if not isinstance(raw_body, dict):
            raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
        if any(str(k).strip().lower() == 'tenant_id' for k in raw_body.keys()):
            raise _http_error(
                422, 'tenant_id_not_allowed',
                '不允许在请求体中传入 tenant_id，租户身份由登录凭据决定',
            )
        try:
            body = SelfCheckSubmitIn.model_validate(raw_body)
        except Exception as exc:
            raise _http_error(422, 'invalid_self_check_answer', '自评勾选参数格式不合法（仅允许 yes/no/uncertain）') from exc

        with session_factory() as session:
            try:
                result = sc_svc.submit_self_check(
                    session,
                    tid,
                    policy_id,
                    body.answers,
                    profile_id=body.profile_id,
                    note=body.note,
                    actor=actor,
                )
                session.commit()
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    return router
