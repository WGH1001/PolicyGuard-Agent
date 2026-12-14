# -*- coding: utf-8 -*-
"""C2 企业档案与双轨智能建档路由。

路由注册顺序铁律：/facets、/smart-intake 必须在 /{enterprise_id} 之前注册。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from backend import auth as auth_mod
from backend.services import dictionary as dict_svc
from backend.services import enterprise as ent_svc
from backend.services import profile as profile_svc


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


async def _parse_json_object(request: Request) -> dict:
    content_type = (request.headers.get('content-type') or '').lower()
    if not content_type.startswith('application/json'):
        raise _http_error(
            415, 'unsupported_media_type',
            'C2 仅接受 application/json 请求，不支持文件上传或表单附件',
        )
    try:
        body = await request.json()
    except Exception as exc:
        raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
    if not isinstance(body, dict):
        raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
    return body


def create_enterprises_router(session_factory) -> APIRouter:
    """构建 /api/enterprises 路由（依赖注入 session_factory）。"""
    router = APIRouter(prefix='/api/enterprises', tags=['enterprises'])

    @router.get('/facets')
    def get_enterprise_facets(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            return dict_svc.get_facets(session)

    @router.post('/smart-intake')
    async def smart_intake(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        raw_body = await _parse_json_object(request)

        try:
            clean = ent_svc.validate_raw_payload(
                raw_body,
                allowed_keys=ent_svc._ALLOWED_SMART_INTAKE_KEYS,
                query_params=request.query_params,
            )
        except ent_svc.EnterpriseServiceError as exc:
            raise _http_error(exc.status_code, exc.code, exc.message) from exc

        def _run() -> dict:
            with session_factory() as session:
                result = ent_svc.smart_intake(
                    session,
                    tid,
                    clean.get('name', ''),
                    clean.get('intro'),
                    actor=actor,
                )
                session.commit()
                return result

        try:
            return await run_in_threadpool(_run)
        except ent_svc.EnterpriseServiceError as exc:
            raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.get('')
    def list_enterprises(
        request: Request,
        include_archived: bool = False,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            items = ent_svc.list_enterprises(session, tid, include_archived=include_archived)
            used, archived_count = ent_svc.count_enterprise_quota(session, tid)
            return {
                'items': items,
                'used': used,
                'limit': ent_svc.MAX_UNARCHIVED_ENTERPRISES,
                'archived_count': archived_count,
            }

    @router.post('', status_code=201)
    async def create_enterprise(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        raw_body = await _parse_json_object(request)
        with session_factory() as session:
            try:
                created = ent_svc.create_enterprise(session, tid, raw_body, actor)
                session.commit()
                return created
            except ent_svc.EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.get('/{enterprise_id}')
    def get_enterprise(
        enterprise_id: int,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            item = ent_svc.get_enterprise(session, tid, enterprise_id)
            if item is None:
                raise _http_error(404, 'enterprise_not_found', '企业档案不存在')
            return item

    @router.patch('/{enterprise_id}')
    async def update_enterprise(
        enterprise_id: int,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        raw_body = await _parse_json_object(request)
        with session_factory() as session:
            try:
                updated = ent_svc.update_enterprise(session, tid, enterprise_id, raw_body, actor)
                session.commit()
                return updated
            except ent_svc.EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/{enterprise_id}/activate')
    def activate_enterprise(
        enterprise_id: int,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                activated = ent_svc.activate_enterprise(session, tid, enterprise_id, actor)
                session.commit()
                return activated
            except ent_svc.EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/{enterprise_id}/archive')
    def archive_enterprise(
        enterprise_id: int,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                archived = ent_svc.archive_enterprise(session, tid, enterprise_id, actor)
                session.commit()
                return archived
            except ent_svc.EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/{enterprise_id}/profile/confirm')
    async def confirm_enterprise_profile(
        enterprise_id: int,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        raw_body = await _parse_json_object(request)
        with session_factory() as session:
            try:
                confirmed = profile_svc.confirm_profile(session, tid, enterprise_id, raw_body, actor)
                session.commit()
                return confirmed
            except ent_svc.EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    return router
