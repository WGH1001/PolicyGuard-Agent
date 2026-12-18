# -*- coding: utf-8 -*-
"""C3 · 官方来源台账与连通性检查路由（全局只读、写操作与检查仅 admin）。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from backend import auth as auth_mod
from backend.schemas import (
    DiscoveryAiSearchIn,
    DiscoveryAiSearchOut,
    DiscoveryBatchIgnoreIn,
    DiscoveryBatchIgnoreOut,
    DiscoveryBatchImportIn,
    DiscoveryBatchImportOut,
    DiscoveryBatchRestoreIn,
    DiscoveryBatchRestoreOut,
    DiscoveryCandidateListOut,
    DiscoveryCandidateOut,
    DiscoveryChannelListOut,
    DiscoveryClearAiOut,
    DiscoveryIgnoreIn,
    DiscoveryPatrolIn,
    DiscoveryPatrolOut,
    DiscoveryRestoreOut,
    DiscoveryRunListOut,
    PolicySourceCheckOut,
    PolicySourceCreateIn,
    PolicySourceItemOut,
    PolicySourceListOut,
)
from backend.services import policy_discovery as disc_svc
from backend.services import policy_discovery_agent as agent_svc
from backend.services import source as src_svc
from backend.services.enterprise import EnterpriseServiceError


def _http_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={'code': code, 'message': message})


def _assert_no_query_tenant_id(request: Request) -> None:
    for qk in request.query_params.keys():
        if str(qk).strip().lower() == 'tenant_id':
            raise _http_error(
                422, 'tenant_id_not_allowed',
                '不允许在查询参数中传入 tenant_id，来源台账为全局共享资源',
            )


def _assert_no_body_tenant_id(raw: dict) -> None:
    if any(str(k).strip().lower() == 'tenant_id' for k in raw.keys()):
        raise _http_error(
            422, 'tenant_id_not_allowed',
            '不允许在请求体中传入 tenant_id，来源台账为全局共享资源',
        )


def _require_admin_actor(user_payload: Optional[dict]) -> dict:
    actor = auth_mod.require_user(user_payload)
    if actor.get('role') != 'admin':
        raise _http_error(403, 'admin_required', '该操作仅系统管理员可执行')
    return actor


def create_sources_router(session_factory) -> APIRouter:
    """构建 /api/sources* 路由。"""
    router = APIRouter(prefix='/api/sources', tags=['sources'])

    @router.get('', response_model=PolicySourceListOut)
    def list_sources(
        request: Request,
        level: Optional[str] = None,
        status: Optional[str] = None,
        origin: Optional[str] = None,
        keyword: Optional[str] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        auth_mod.require_user(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            return src_svc.list_sources(
                session, level=level, status=status, origin=origin, keyword=keyword,
            )

    @router.post('', response_model=PolicySourceItemOut, status_code=201)
    async def create_source(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        try:
            raw = await request.json()
        except Exception as exc:
            raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
        if not isinstance(raw, dict):
            raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
        _assert_no_body_tenant_id(raw)
        try:
            body = PolicySourceCreateIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '来源登记参数格式不合法') from exc

        with session_factory() as session:
            try:
                result = src_svc.create_source(
                    session,
                    source_name=body.source_name,
                    source_id=body.source_id,
                    source_type=body.source_type,
                    publisher=body.publisher,
                    source_url=body.source_url,
                    access_mode=body.access_mode,
                    level=body.level,
                    region_scope=body.region_scope,
                    owner=body.owner,
                    status=body.status,
                    update_frequency=body.update_frequency,
                    notes=body.notes,
                    actor=actor,
                )
                session.commit()
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.get('/discovery/channels', response_model=DiscoveryChannelListOut)
    def get_discovery_channels(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            return disc_svc.list_discovery_channels(session)

    @router.post('/discovery/patrol', response_model=DiscoveryPatrolOut)
    async def run_discovery_patrol(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        try:
            raw = await request.json()
        except Exception:
            raw = {}
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
        _assert_no_body_tenant_id(raw)
        try:
            body = DiscoveryPatrolIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '巡检参数格式不合法') from exc

        def _run() -> dict:
            with session_factory() as session:
                try:
                    result = disc_svc.run_channel_patrol(
                        session,
                        channel_ids=body.channel_ids,
                        limit_per_channel=body.limit_per_channel,
                        actor=actor,
                    )
                    session.commit()
                    disc_svc.flush_pending_cache_deletes(session)
                    return result
                except EnterpriseServiceError as exc:
                    session.rollback()
                    raise _http_error(exc.status_code, exc.code, exc.message) from exc

        return await run_in_threadpool(_run)

    @router.post('/discovery/ai-search', response_model=DiscoveryAiSearchOut)
    async def run_ai_discovery_search(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        try:
            raw = await request.json()
        except Exception as exc:
            raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
        if not isinstance(raw, dict):
            raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
        _assert_no_body_tenant_id(raw)
        try:
            body = DiscoveryAiSearchIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', 'AI 政策发现请求参数不合法') from exc

        def _run() -> dict:
            with session_factory() as session:
                try:
                    result = agent_svc.run_ai_policy_discovery(
                        session,
                        query=body.query,
                        region_codes=body.region_codes,
                        max_candidates=body.max_candidates,
                        clear_previous_pending=True,
                        actor=actor,
                    )
                    session.commit()
                    disc_svc.flush_pending_cache_deletes(session)
                    return result
                except EnterpriseServiceError as exc:
                    session.rollback()
                    raise _http_error(exc.status_code, exc.code, exc.message) from exc

        return await run_in_threadpool(_run)

    @router.get('/discovery/runs', response_model=DiscoveryRunListOut)
    def list_discovery_runs(
        request: Request,
        limit: int = 20,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            return disc_svc.list_discovery_runs(session, limit=limit)

    @router.get('/discovery/candidates', response_model=DiscoveryCandidateListOut)
    def list_discovery_candidates(
        request: Request,
        status: Optional[str] = None,
        region_code: Optional[str] = None,
        discovery_mode: Optional[str] = None,
        verification_status: Optional[str] = None,
        dup_status: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            return disc_svc.list_discovery_candidates(
                session,
                status=status,
                region_code=region_code,
                discovery_mode=discovery_mode,
                verification_status=verification_status,
                dup_status=dup_status,
                current_user_sub=actor.get('sub'),
                page=page,
                page_size=page_size,
            )

    @router.post('/discovery/candidates/clear-ai', response_model=DiscoveryClearAiOut)
    async def clear_ai_discovery_candidates(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        try:
            raw = await request.json()
        except Exception:
            raw = {}
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
        _assert_no_body_tenant_id(raw)

        with session_factory() as session:
            try:
                cleared = disc_svc.clear_ai_pending_candidates(session, owner_sub=actor.get('sub'))
                from backend.models import AuditLog
                import json as _json
                session.add(AuditLog(
                    user_name=str(actor.get('sub') or 'admin'),
                    role=str(actor.get('role') or 'admin'),
                    tenant_id=actor.get('tenant_id'),
                    action='policy_discovery_clear_ai',
                    target='discovery_candidates:ai_pending',
                    detail=_json.dumps({'cleared_count': cleared}, ensure_ascii=False),
                    created_at=disc_svc._utc_now(),
                ))
                session.commit()
                disc_svc.flush_pending_cache_deletes(session)
                return {'ok': True, 'cleared_count': cleared}
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/discovery/candidates/batch-import', response_model=DiscoveryBatchImportOut)
    async def batch_import_discovery_candidates(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        try:
            raw = await request.json()
        except Exception as exc:
            raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
        if not isinstance(raw, dict):
            raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
        _assert_no_body_tenant_id(raw)
        try:
            body = DiscoveryBatchImportIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '批量入库参数不合法') from exc

        with session_factory() as session:
            try:
                result = disc_svc.batch_import_candidates(
                    session,
                    items=[item.model_dump() for item in body.items],
                    actor=actor,
                )
                session.commit()
                disc_svc.flush_pending_cache_deletes(session)
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/discovery/candidates/batch-ignore', response_model=DiscoveryBatchIgnoreOut)
    async def batch_ignore_discovery_candidates(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        try:
            raw = await request.json()
        except Exception as exc:
            raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
        if not isinstance(raw, dict):
            raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
        _assert_no_body_tenant_id(raw)
        try:
            body = DiscoveryBatchIgnoreIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '批量不再推荐参数不合法') from exc

        with session_factory() as session:
            try:
                result = disc_svc.batch_ignore_candidates(
                    session,
                    candidate_ids=body.candidate_ids,
                    status=body.status,
                    actor=actor,
                )
                session.commit()
                disc_svc.flush_pending_cache_deletes(session)
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/discovery/candidates/batch-restore', response_model=DiscoveryBatchRestoreOut)
    async def batch_restore_discovery_candidates(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        try:
            raw = await request.json()
        except Exception as exc:
            raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
        if not isinstance(raw, dict):
            raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
        _assert_no_body_tenant_id(raw)
        try:
            body = DiscoveryBatchRestoreIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '批量撤回参数不合法') from exc

        with session_factory() as session:
            try:
                result = disc_svc.batch_restore_candidates(
                    session,
                    candidate_ids=body.candidate_ids,
                    actor=actor,
                )
                session.commit()
                disc_svc.flush_pending_cache_deletes(session)
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/discovery/candidates/{candidate_id}/restore', response_model=DiscoveryRestoreOut)
    async def restore_discovery_candidate(
        candidate_id: str,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                result = disc_svc.restore_candidate(
                    session,
                    candidate_id=candidate_id,
                    actor=actor,
                )
                session.commit()
                disc_svc.flush_pending_cache_deletes(session)
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/discovery/candidates/{candidate_id}/ignore', response_model=DiscoveryCandidateOut)
    async def ignore_discovery_candidate(
        candidate_id: str,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        try:
            raw = await request.json()
        except Exception:
            raw = {}
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
        _assert_no_body_tenant_id(raw)
        try:
            body = DiscoveryIgnoreIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '忽略参数不合法') from exc

        with session_factory() as session:
            try:
                result = disc_svc.ignore_candidate(
                    session,
                    candidate_id=candidate_id,
                    status=body.status,
                    actor=actor,
                )
                session.commit()
                disc_svc.flush_pending_cache_deletes(session)
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.patch('/{source_id}', response_model=PolicySourceItemOut)
    async def update_source(
        source_id: str,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        try:
            raw = await request.json()
        except Exception as exc:
            raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
        if not isinstance(raw, dict):
            raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
        _assert_no_body_tenant_id(raw)

        with session_factory() as session:
            try:
                result = src_svc.update_source(session, source_id, fields=raw, actor=actor)
                session.commit()
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/{source_id}/check', response_model=PolicySourceCheckOut)
    async def check_source(
        source_id: str,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)

        def _run() -> dict:
            with session_factory() as session:
                try:
                    result = src_svc.check_source_connectivity(session, source_id, actor=actor)
                    session.commit()
                    return result
                except EnterpriseServiceError as exc:
                    session.rollback()
                    raise _http_error(exc.status_code, exc.code, exc.message) from exc

        return await run_in_threadpool(_run)

    return router
