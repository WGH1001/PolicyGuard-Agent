# -*- coding: utf-8 -*-
"""C3 · 全局政策库检索、facets、版本附件溯源、手动保底导入与状态维护路由。

重要：本路由必须在 backend/main.py 中注册在 create_interpretations_router 之前，
防止 /api/policies/facets 与 /api/policies/import 被 /{policy_id} 吞掉。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from backend import auth as auth_mod
from backend.schemas import (
    PolicyBackfillBatchIn,
    PolicyBackfillBatchOut,
    PolicyBackfillUrlIn,
    PolicyBackfillUrlOut,
    PolicyFacetsOut,
    PolicyFetchUrlIn,
    PolicyFetchUrlOut,
    PolicyImportResultOut,
    PolicyImportUrlIn,
    PolicyListItemOut,
    PolicyListResponseOut,
    PolicyUpdateBatchIn,
    PolicyUpdateBatchOut,
    PolicyUpdateCheckOut,
    PolicyVersionsOut,
)
from backend.services import policy as pol_svc
from backend.services import policy_discovery as disc_svc
from backend.services import policy_update as upd_svc
from backend.services.enterprise import EnterpriseServiceError


def _http_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={'code': code, 'message': message})


def _assert_no_query_tenant_id(request: Request) -> None:
    for qk in request.query_params.keys():
        if str(qk).strip().lower() == 'tenant_id':
            raise _http_error(
                422, 'tenant_id_not_allowed',
                '不允许在查询参数中传入 tenant_id，政策库为全局共享资源',
            )


def _assert_no_key_tenant_id(keys) -> None:
    for k in keys:
        if str(k).strip().lower() == 'tenant_id':
            raise _http_error(
                422, 'tenant_id_not_allowed',
                '不允许在请求体中传入 tenant_id，政策库为全局共享资源',
            )


def _require_admin_actor(user_payload: Optional[dict]) -> dict:
    actor = auth_mod.require_user(user_payload)
    if actor.get('role') != 'admin':
        raise _http_error(403, 'admin_required', '该操作仅系统管理员可执行')
    return actor


def _parse_industry_codes(raw_val) -> list[str]:
    if raw_val is None:
        return []
    if isinstance(raw_val, list):
        out: list[str] = []
        for entry in raw_val:
            for part in str(entry or '').split(','):
                cleaned = part.strip()
                if cleaned:
                    out.append(cleaned)
        return out
    return [p.strip() for p in str(raw_val).split(',') if p.strip()]


def create_policies_router(session_factory) -> APIRouter:
    """构建 /api/policies 静态与维护路由（必须先于 interpretations 路由注册）。"""
    router = APIRouter(prefix='/api/policies', tags=['policies-library'])

    @router.get('', response_model=PolicyListResponseOut)
    def list_policies(
        request: Request,
        page: int = 1,
        page_size: int = 20,
        keyword: Optional[str] = None,
        region_code: Optional[str] = None,
        industry_code: Optional[str] = None,
        policy_type: Optional[str] = None,
        status: Optional[str] = None,
        content_status: Optional[str] = None,
        source_id: Optional[str] = None,
        sort: str = 'published_desc',
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        auth_mod.require_user(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            return pol_svc.list_policies(
                session,
                page=page,
                page_size=page_size,
                keyword=keyword,
                region_code=region_code,
                industry_code=industry_code,
                policy_type=policy_type,
                status=status,
                content_status=content_status,
                source_id=source_id,
                sort=sort,
            )

    @router.get('/facets', response_model=PolicyFacetsOut)
    def get_facets(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        auth_mod.require_user(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            return pol_svc.get_policy_facets(session)

    @router.post('/import', response_model=PolicyImportResultOut, status_code=201)
    async def import_policy(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)

        content_type = (request.headers.get('content-type') or '').lower()
        raw_bytes: bytes
        ext: str
        fields: dict

        if content_type.startswith('multipart/form-data'):
            form = await request.form()
            _assert_no_key_tenant_id(form.keys())
            upload = form.get('file')
            if upload is None or not hasattr(upload, 'read'):
                raise _http_error(422, 'required_field_missing', '请上传 .html / .htm / .txt / .md / .docx / .pdf 政策文件')
            filename = str(getattr(upload, 'filename', '') or '').strip()
            ext = Path(filename).suffix.lower()
            if ext not in pol_svc.ALLOWED_IMPORT_EXTS:
                raise _http_error(
                    422, 'unsupported_import_format',
                    '仅支持 .html / .htm / .txt / .md / .docx / .pdf 格式文件',
                )
            raw_bytes = await upload.read()
            ind_list = form.getlist('industry_codes') if hasattr(form, 'getlist') else []
            fields = {
                'title': str(form.get('title') or ''),
                'source_id': str(form.get('source_id') or ''),
                'region_code': str(form.get('region_code') or ''),
                'policy_type': str(form.get('policy_type') or ''),
                'industry_codes': _parse_industry_codes(ind_list),
                'issuer': form.get('issuer'),
                'document_no': form.get('document_no'),
                'published_at': form.get('published_at'),
                'effective_from': form.get('effective_from'),
                'effective_to': form.get('effective_to'),
                'deadline': form.get('deadline'),
                'status': str(form.get('status') or 'active'),
                'source_url': form.get('source_url'),
                'revision_of': form.get('revision_of'),
                'supersedes': form.get('supersedes'),
            }
        elif content_type.startswith('application/json'):
            try:
                body = await request.json()
            except Exception as exc:
                raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
            if not isinstance(body, dict):
                raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
            _assert_no_key_tenant_id(body.keys())
            raw_text = body.get('raw_text')
            if not isinstance(raw_text, str) or not raw_text.strip():
                raise _http_error(422, 'required_field_missing', '粘贴导入必须提供非空 raw_text 正文')
            raw_bytes = raw_text.encode('utf-8')
            ext = '.txt'
            fields = {
                'title': str(body.get('title') or ''),
                'source_id': str(body.get('source_id') or ''),
                'region_code': str(body.get('region_code') or ''),
                'policy_type': str(body.get('policy_type') or ''),
                'industry_codes': _parse_industry_codes(body.get('industry_codes')),
                'issuer': body.get('issuer'),
                'document_no': body.get('document_no'),
                'published_at': body.get('published_at'),
                'effective_from': body.get('effective_from'),
                'effective_to': body.get('effective_to'),
                'deadline': body.get('deadline'),
                'status': str(body.get('status') or 'active'),
                'source_url': body.get('source_url'),
                'revision_of': body.get('revision_of'),
                'supersedes': body.get('supersedes'),
            }
        else:
            raise _http_error(
                415, 'unsupported_media_type',
                '仅支持 multipart/form-data 文件上传或 application/json 正文粘贴导入',
            )

        with session_factory() as session:
            try:
                result = pol_svc.import_manual_policy(
                    session,
                    raw_bytes=raw_bytes,
                    ext=ext,
                    title=fields['title'],
                    source_id=fields['source_id'],
                    region_code=fields['region_code'],
                    policy_type=fields['policy_type'],
                    industry_codes=fields['industry_codes'],
                    issuer=str(fields['issuer']) if fields['issuer'] is not None else None,
                    document_no=str(fields['document_no']) if fields['document_no'] is not None else None,
                    published_at=str(fields['published_at']) if fields['published_at'] is not None else None,
                    effective_from=str(fields['effective_from']) if fields['effective_from'] is not None else None,
                    effective_to=str(fields['effective_to']) if fields['effective_to'] is not None else None,
                    deadline=str(fields['deadline']) if fields['deadline'] is not None else None,
                    status=fields['status'],
                    source_url=str(fields['source_url']) if fields['source_url'] is not None else None,
                    revision_of=str(fields['revision_of']) if fields['revision_of'] is not None else None,
                    supersedes=str(fields['supersedes']) if fields['supersedes'] is not None else None,
                    actor=actor,
                )
                session.commit()
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/fetch-url', response_model=PolicyFetchUrlOut)
    async def fetch_policy_url(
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
        _assert_no_key_tenant_id(raw.keys())
        try:
            body = PolicyFetchUrlIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', 'URL 抓取参数格式不合法') from exc

        def _run() -> dict:
            with session_factory() as session:
                try:
                    result = disc_svc.fetch_single_url_preview(
                        session,
                        url=body.url,
                        source_id=body.source_id,
                        region_code=body.region_code,
                        policy_type=body.policy_type,
                        actor=actor,
                    )
                    session.commit()
                    disc_svc.flush_pending_cache_deletes(session)
                    return result
                except EnterpriseServiceError as exc:
                    session.rollback()
                    raise _http_error(exc.status_code, exc.code, exc.message) from exc

        return await run_in_threadpool(_run)

    @router.post('/import-url', response_model=PolicyImportResultOut, status_code=201)
    async def import_policy_from_url(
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
        _assert_no_key_tenant_id(raw.keys())
        try:
            body = PolicyImportUrlIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', 'URL 入库参数不合法') from exc

        with session_factory() as session:
            try:
                result = disc_svc.import_url_candidate(
                    session,
                    candidate_id=body.candidate_id,
                    overrides=body.model_dump(exclude={'candidate_id'}),
                    actor=actor,
                )
                session.commit()
                disc_svc.flush_pending_cache_deletes(session)
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/backfill-link-only-batch', response_model=PolicyBackfillBatchOut)
    async def backfill_link_only_batch(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        raw: dict = {}
        body_bytes = await request.body()
        if body_bytes.strip():
            try:
                parsed = await request.json()
            except Exception as exc:
                raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
            if not isinstance(parsed, dict):
                raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
            _assert_no_key_tenant_id(parsed.keys())
            raw = parsed
        try:
            body = PolicyBackfillBatchIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '批量补抓参数不合法') from exc

        def _run() -> dict:
            with session_factory() as session:
                try:
                    res = pol_svc.backfill_link_only_batch(
                        session,
                        policy_ids=body.policy_ids,
                        limit=body.limit,
                        actor=actor,
                    )
                    session.commit()
                    return res
                except EnterpriseServiceError as exc:
                    session.rollback()
                    raise _http_error(exc.status_code, exc.code, exc.message) from exc

        return await run_in_threadpool(_run)

    @router.post('/check-updates-batch', response_model=PolicyUpdateBatchOut)
    async def check_updates_batch(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        raw: dict = {}
        body_bytes = await request.body()
        if body_bytes.strip():
            try:
                parsed = await request.json()
            except Exception as exc:
                raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
            if not isinstance(parsed, dict):
                raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
            _assert_no_key_tenant_id(parsed.keys())
            raw = parsed
        try:
            body = PolicyUpdateBatchIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '批量更新检测参数不合法') from exc

        def _run() -> dict:
            with session_factory() as session:
                try:
                    res = upd_svc.check_policies_official_updates_batch(
                        session,
                        policy_ids=body.policy_ids,
                        limit=body.limit,
                        actor=actor,
                    )
                    session.commit()
                    return res
                except EnterpriseServiceError as exc:
                    session.rollback()
                    raise _http_error(exc.status_code, exc.code, exc.message) from exc

        return await run_in_threadpool(_run)

    @router.post('/{policy_id}/backfill-url', response_model=PolicyBackfillUrlOut)
    async def backfill_policy_from_url(
        policy_id: str,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        override_url: Optional[str] = None
        body_bytes = await request.body()
        if body_bytes.strip():
            try:
                raw = await request.json()
            except Exception as exc:
                raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
            if not isinstance(raw, dict):
                raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
            _assert_no_key_tenant_id(raw.keys())
            try:
                parsed_in = PolicyBackfillUrlIn.model_validate(raw)
                override_url = parsed_in.source_url
            except Exception as exc:
                raise _http_error(422, 'invalid_payload', '补抓 URL 参数不合法') from exc

        def _run() -> dict:
            with session_factory() as session:
                try:
                    res = pol_svc.backfill_link_only_policy_from_url(
                        session,
                        policy_id,
                        override_url=override_url,
                        actor=actor,
                    )
                    session.commit()
                    return res
                except EnterpriseServiceError as exc:
                    session.rollback()
                    raise _http_error(exc.status_code, exc.code, exc.message) from exc

        return await run_in_threadpool(_run)

    @router.post('/{policy_id}/backfill-file', response_model=PolicyImportResultOut)
    async def backfill_policy_from_file(
        policy_id: str,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)
        content_type = (request.headers.get('content-type') or '').lower()
        raw_bytes: bytes
        ext: str
        override_url: Optional[str] = None

        if content_type.startswith('multipart/form-data'):
            form = await request.form()
            _assert_no_key_tenant_id(form.keys())
            upload = form.get('file')
            if upload is None or not hasattr(upload, 'read'):
                raise _http_error(422, 'required_field_missing', '请上传 .html / .htm / .txt / .md / .docx / .pdf 政策文件')
            filename = str(getattr(upload, 'filename', '') or '').strip()
            ext = Path(filename).suffix.lower()
            if ext not in pol_svc.ALLOWED_IMPORT_EXTS:
                raise _http_error(
                    422,
                    'unsupported_import_format',
                    '仅支持 .html / .htm / .txt / .md / .docx / .pdf 格式文件',
                )
            raw_bytes = await upload.read()
            raw_u = form.get('source_url')
            if isinstance(raw_u, str) and raw_u.strip():
                override_url = raw_u.strip()
        elif content_type.startswith('application/json'):
            try:
                body = await request.json()
            except Exception as exc:
                raise _http_error(422, 'invalid_json', '请求体不是合法 JSON') from exc
            if not isinstance(body, dict):
                raise _http_error(422, 'invalid_payload', '请求体必须是 JSON 对象')
            _assert_no_key_tenant_id(body.keys())
            raw_text = body.get('raw_text')
            if not isinstance(raw_text, str) or not raw_text.strip():
                raise _http_error(422, 'required_field_missing', '粘贴补齐必须提供非空 raw_text 正文')
            raw_bytes = raw_text.encode('utf-8')
            ext = '.txt'
            if isinstance(body.get('source_url'), str) and body['source_url'].strip():
                override_url = body['source_url'].strip()
        else:
            raise _http_error(
                415,
                'unsupported_media_type',
                '仅支持 multipart/form-data 文件上传或 application/json 正文粘贴补齐',
            )

        with session_factory() as session:
            try:
                result = pol_svc.backfill_link_only_policy_bytes(
                    session,
                    policy_id,
                    raw_bytes=raw_bytes,
                    ext=ext,
                    source_url=override_url,
                    actor=actor,
                )
                session.commit()
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/{policy_id}/check-update', response_model=PolicyUpdateCheckOut)
    async def check_policy_update(
        policy_id: str,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = _require_admin_actor(user_payload)
        _assert_no_query_tenant_id(request)

        def _run() -> dict:
            with session_factory() as session:
                try:
                    res = upd_svc.check_policy_official_update(
                        session,
                        policy_id,
                        actor=actor,
                    )
                    session.commit()
                    return res
                except EnterpriseServiceError as exc:
                    session.rollback()
                    raise _http_error(exc.status_code, exc.code, exc.message) from exc

        return await run_in_threadpool(_run)

    @router.get('/{policy_id}/versions', response_model=PolicyVersionsOut)
    def get_versions(
        policy_id: str,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        auth_mod.require_user(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                return pol_svc.get_policy_versions(session, policy_id)
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.patch('/{policy_id}/status', response_model=PolicyListItemOut)
    async def patch_status(
        policy_id: str,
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
        _assert_no_key_tenant_id(raw.keys())

        with session_factory() as session:
            try:
                result = pol_svc.update_policy_status(session, policy_id, raw_fields=raw, actor=actor)
                session.commit()
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    return router
