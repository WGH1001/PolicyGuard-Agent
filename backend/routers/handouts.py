# -*- coding: utf-8 -*-
"""C8 · 一页纸 A4 政策速递路由（只读已发布解读，无则显式返回 status='absent'）。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError

from backend import auth as auth_mod
from backend.schemas import (
    HandoutAvailableListOut,
    HandoutBatchIn,
    HandoutBatchResponseOut,
    HandoutResponseOut,
)
from backend.services.calendar import parse_iso_date
from backend.services.enterprise import EnterpriseServiceError
from core import handout as handout_mod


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


def create_handouts_router(session_factory) -> APIRouter:
    """构建 /api/handout/available 与 /api/policies/{policy_id}/handout 路由。"""
    router = APIRouter(tags=['handouts'])

    @router.get('/api/handout/available', response_model=HandoutAvailableListOut)
    def get_available_handouts(
        request: Request,
        profile_id: Optional[int] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                return handout_mod.list_available_handouts(session, tid, profile_id=profile_id)
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/api/handout/batch', response_model=HandoutBatchResponseOut)
    async def post_batch_handouts(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        ctype = (request.headers.get('content-type') or '').lower()
        if 'application/json' not in ctype:
            raise _http_error(415, 'unsupported_media_type', '请求体必须为 application/json')
        try:
            raw_body = await request.json()
        except Exception as exc:
            raise _http_error(422, 'invalid_json', '请求体 JSON 格式错误') from exc
        if not isinstance(raw_body, dict):
            raise _http_error(422, 'invalid_payload', '请求体必须为 JSON 对象')
        for k in raw_body.keys():
            if str(k).strip().lower() == 'tenant_id':
                raise _http_error(
                    422, 'tenant_id_not_allowed',
                    '不允许在请求体中传入 tenant_id，租户身份由登录凭据决定',
                )
        try:
            payload = HandoutBatchIn.model_validate(raw_body)
        except ValidationError as exc:
            raise _http_error(422, 'invalid_payload', '批量一页纸参数校验失败') from exc

        with session_factory() as session:
            try:
                ref_date = parse_iso_date(payload.as_of, 'as_of')
                return handout_mod.build_batch_handouts(
                    session,
                    tid,
                    policy_ids=payload.policy_ids,
                    profile_id=payload.profile_id,
                    as_of=ref_date,
                    applicable_only=payload.applicable_only,
                    tiers=payload.tiers,
                    keyword=payload.keyword,
                )
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.get('/api/policies/{policy_id}/handout', response_model=HandoutResponseOut)
    def get_policy_handout(
        policy_id: str,
        request: Request,
        profile_id: Optional[int] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                return handout_mod.build_handout(session, tid, policy_id, profile_id=profile_id)
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    return router
