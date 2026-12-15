# -*- coding: utf-8 -*-
"""C7 · 申报日历与分级提醒路由（F10）。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request

from backend import auth as auth_mod
from backend.schemas import (
    CalendarListOut,
    CalendarObligationOut,
    CalendarObligationUpdateIn,
    CalendarSyncIn,
    CalendarSyncOut,
)
from backend.services import calendar as cal_svc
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


def create_calendar_router(session_factory) -> APIRouter:
    """构建 /api/calendar* 路由。"""
    router = APIRouter(prefix='/api/calendar', tags=['calendar'])

    @router.get('', response_model=CalendarListOut)
    def list_calendar(
        request: Request,
        as_of: Optional[str] = None,
        month: Optional[str] = None,
        obligation_type: Optional[str] = None,
        remind_level: Optional[str] = None,
        status: Optional[str] = None,
        profile_id: Optional[int] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                ref_date = cal_svc.parse_iso_date(as_of, 'as_of')
                return cal_svc.list_calendar_obligations(
                    session,
                    tid,
                    as_of=ref_date,
                    month=month,
                    obligation_type=obligation_type,
                    remind_level=remind_level,
                    status=status,
                    profile_id=profile_id,
                )
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/sync', response_model=CalendarSyncOut)
    async def sync_calendar(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        raw_bytes = await request.body()
        if raw_bytes.strip():
            try:
                raw = await request.json()
            except Exception as exc:
                raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
            if not isinstance(raw, dict):
                raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
            _assert_no_body_tenant_id(raw)
        else:
            raw = {}
        try:
            body = CalendarSyncIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '日历同步参数格式不合法') from exc

        with session_factory() as session:
            try:
                ref_date = cal_svc.parse_iso_date(body.as_of, 'as_of')
                result = cal_svc.sync_calendar_obligations(
                    session, tid, profile_id=body.profile_id, as_of=ref_date, actor=actor,
                )
                session.commit()
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.patch('/obligations/{obligation_id}', response_model=CalendarObligationOut)
    async def update_obligation(
        obligation_id: int,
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
            body = CalendarObligationUpdateIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_calendar_status', '日历义务更新参数不合法') from exc

        with session_factory() as session:
            try:
                has_due = 'due_at' in raw
                due_dt = cal_svc.parse_iso_date(body.due_at, 'due_at') if has_due else None
                ref_dt = cal_svc.parse_iso_date(body.as_of, 'as_of')
                result = cal_svc.update_calendar_obligation(
                    session,
                    tid,
                    obligation_id,
                    status=body.status,
                    due_at=due_dt,
                    has_due_at=has_due,
                    note=body.note,
                    has_note='note' in raw,
                    as_of=ref_dt,
                    actor=actor,
                )
                session.commit()
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    return router
