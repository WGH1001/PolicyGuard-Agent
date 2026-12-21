# -*- coding: utf-8 -*-
"""C6/C9.7b/C9.11 · 政策问答路由（多附件沙盒 + 流式/同步提问 + 撤回删除 + 清空会话）。"""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import queue
import threading
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from backend import auth as auth_mod
from backend.schemas import (
    QaAskIn,
    QaAskStreamIn,
    QaAttachmentDeleteOut,
    QaAttachmentOut,
    QaPolicyOptionOut,
    QaRecordDeleteOut,
    QaRecordListOut,
    QaRecordOut,
    QaSessionClearOut,
    QaSessionCreateIn,
    QaSessionDeleteOut,
    QaSessionListOut,
    QaSessionOut,
    QaSessionUpdateIn,
)
from backend.services import qa as qa_svc
from backend.services.enterprise import EnterpriseServiceError

_UPLOAD_CHUNK_BYTES = 64 * 1024


def _format_sse(event_name: str, data: dict) -> str:
    return f'event: {event_name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'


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


async def _stream_upload_to_disk(
    upload: Any,
    disk_path: Path,
    *,
    check_nul: bool,
) -> tuple[int, str, bytes, bool]:
    hasher = hashlib.sha256()
    total_size = 0
    head_buf = bytearray()
    has_nul = False
    try:
        with disk_path.open('wb') as fp:
            while True:
                chunk = await upload.read(_UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                fp.write(chunk)
                hasher.update(chunk)
                total_size += len(chunk)
                if len(head_buf) < 8192:
                    head_buf.extend(chunk[: 8192 - len(head_buf)])
                if check_nul and not has_nul and b'\x00' in chunk:
                    has_nul = True
    except Exception:
        qa_svc._unlink_attachment_files(str(disk_path))
        raise
    return total_size, hasher.hexdigest(), bytes(head_buf), has_nul


def create_qa_router(session_factory) -> APIRouter:
    """构建 /api/qa* 路由。"""
    router = APIRouter(prefix='/api/qa', tags=['qa'])

    @router.get('/policies', response_model=list[QaPolicyOptionOut])
    def list_qa_policies(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, _tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            return qa_svc.list_qa_policies(session)

    @router.get('/sessions', response_model=QaSessionListOut)
    def list_sessions(
        request: Request,
        q: Optional[str] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            return qa_svc.list_qa_sessions(session, tid, q=q)

    @router.post('/sessions', response_model=QaSessionOut)
    async def create_session(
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
        if any(str(k).strip().lower() == 'tenant_id' for k in raw.keys()):
            raise _http_error(
                422, 'tenant_id_not_allowed',
                '不允许在请求体中传入 tenant_id，租户身份由登录凭据决定',
            )
        try:
            body = QaSessionCreateIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '创建会话参数格式不合法') from exc

        with session_factory() as session:
            try:
                result = qa_svc.create_qa_session(
                    session,
                    tid,
                    policy_id=body.policy_id,
                    title=body.title,
                    is_pinned=body.is_pinned,
                    actor=actor,
                )
                session.commit()
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.patch('/sessions/{session_id}', response_model=QaSessionOut)
    async def update_session(
        session_id: int,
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
        if any(str(k).strip().lower() == 'tenant_id' for k in raw.keys()):
            raise _http_error(
                422, 'tenant_id_not_allowed',
                '不允许在请求体中传入 tenant_id，租户身份由登录凭据决定',
            )
        try:
            body = QaSessionUpdateIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '更新会话参数格式不合法') from exc

        has_title = 'title' in raw
        with session_factory() as session:
            try:
                result = qa_svc.update_qa_session(
                    session,
                    tid,
                    session_id,
                    title=body.title,
                    has_title=has_title,
                    is_pinned=body.is_pinned,
                    actor=actor,
                )
                session.commit()
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.delete('/sessions/{session_id}', response_model=QaSessionDeleteOut)
    def delete_session(
        session_id: int,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                result = qa_svc.delete_qa_session(session, tid, session_id, actor=actor)
                session.commit()
                qa_svc.flush_pending_attachment_deletes(session)
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/attachments', response_model=list[QaAttachmentOut])
    async def upload_attachments(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        try:
            form = await request.form()
        except Exception as exc:
            raise _http_error(422, 'invalid_multipart', '请使用 multipart/form-data 上传附件') from exc

        for fk in form.keys():
            if str(fk).strip().lower() == 'tenant_id':
                raise _http_error(
                    422, 'tenant_id_not_allowed',
                    '不允许在表单中传入 tenant_id，租户身份由登录凭据决定',
                )

        raw_policy_id = form.get('policy_id')
        if raw_policy_id is None:
            raw_policy_id = request.query_params.get('policy_id')
        policy_id = str(raw_policy_id).strip() if isinstance(raw_policy_id, str) and raw_policy_id.strip() else None

        raw_session_id = form.get('session_id')
        if raw_session_id is None:
            raw_session_id = request.query_params.get('session_id')
        session_id: Optional[int] = None
        if isinstance(raw_session_id, str) and raw_session_id.strip():
            try:
                session_id = int(raw_session_id.strip())
            except ValueError as exc:
                raise _http_error(422, 'invalid_session_id', '会话编号格式不合法') from exc

        uploads = []
        for field_name in ('files', 'file'):
            for item in form.getlist(field_name):
                if hasattr(item, 'filename') and hasattr(item, 'read'):
                    uploads.append(item)
        if not uploads:
            raise _http_error(422, 'no_attachment_uploaded', '请至少选择一个补充材料文件')

        staged: list[dict[str, Any]] = []
        written_paths: list[str] = []
        try:
            for up in uploads:
                display_name, file_ext, disk_path = qa_svc.prepare_attachment_disk_target(
                    tid, getattr(up, 'filename', None),
                )
                written_paths.append(str(disk_path))
                file_size, sha256, head_bytes, has_nul = await _stream_upload_to_disk(
                    up, disk_path, check_nul=(file_ext in ('.txt', '.md')),
                )
                staged.append({
                    'display_name': display_name,
                    'file_ext': file_ext,
                    'disk_path': disk_path,
                    'file_size': file_size,
                    'sha256': sha256,
                    'head_bytes': head_bytes,
                    'has_nul': has_nul,
                })
        except EnterpriseServiceError as exc:
            for p in written_paths:
                qa_svc._unlink_attachment_files(p)
            raise _http_error(exc.status_code, exc.code, exc.message) from exc
        except Exception as exc:
            for p in written_paths:
                qa_svc._unlink_attachment_files(p)
            raise _http_error(500, 'attachment_upload_failed', '附件上传失败，请稍后重试') from exc

        def _register_all() -> list[dict[str, Any]]:
            with session_factory() as session:
                results: list[dict[str, Any]] = []
                try:
                    for item in staged:
                        results.append(qa_svc.register_qa_attachment_from_disk(
                            session,
                            tid,
                            display_name=item['display_name'],
                            file_ext=item['file_ext'],
                            disk_path=item['disk_path'],
                            file_size=item['file_size'],
                            sha256=item['sha256'],
                            head_bytes=item['head_bytes'],
                            has_nul=item['has_nul'],
                            policy_id=policy_id,
                            session_id=session_id,
                            actor=actor,
                        ))
                    session.commit()
                    return results
                except EnterpriseServiceError as exc:
                    session.rollback()
                    for p in written_paths:
                        qa_svc._unlink_attachment_files(p)
                    raise _http_error(exc.status_code, exc.code, exc.message) from exc
                except Exception as exc:
                    session.rollback()
                    for p in written_paths:
                        qa_svc._unlink_attachment_files(p)
                    raise _http_error(500, 'attachment_parse_failed', '附件解析失败，请稍后重试') from exc

        return await run_in_threadpool(_register_all)

    @router.get('/attachments', response_model=list[QaAttachmentOut])
    def list_attachments(
        request: Request,
        policy_id: Optional[str] = None,
        session_id: Optional[int] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                return qa_svc.list_qa_attachments(session, tid, policy_id=policy_id, session_id=session_id)
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.delete('/attachments/{attachment_id}', response_model=QaAttachmentDeleteOut)
    def delete_attachment(
        attachment_id: int,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                result = qa_svc.delete_qa_attachment(session, tid, attachment_id, actor=actor)
                session.commit()
                qa_svc.flush_pending_attachment_deletes(session)
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/ask', response_model=QaRecordOut)
    async def ask_qa(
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
        if any(str(k).strip().lower() == 'tenant_id' for k in raw.keys()):
            raise _http_error(
                422, 'tenant_id_not_allowed',
                '不允许在请求体中传入 tenant_id，租户身份由登录凭据决定',
            )
        try:
            body = QaAskIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '提问参数格式不合法') from exc

        def _run() -> dict:
            with session_factory() as session:
                try:
                    result = qa_svc.ask_policy_qa(
                        session,
                        tid,
                        body.question,
                        policy_id=body.policy_id,
                        session_id=body.session_id,
                        profile_id=body.profile_id,
                        history_turns=body.history_turns,
                        attachment_ids=body.attachment_ids,
                        replace_record_id=body.replace_record_id,
                        enable_react=body.enable_react,
                        actor=actor,
                    )
                    session.commit()
                    return result
                except EnterpriseServiceError as exc:
                    session.rollback()
                    raise _http_error(exc.status_code, exc.code, exc.message) from exc

        return await run_in_threadpool(_run)

    @router.post('/ask/stream')
    async def ask_qa_stream(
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
        if any(str(k).strip().lower() == 'tenant_id' for k in raw.keys()):
            raise _http_error(
                422, 'tenant_id_not_allowed',
                '不允许在请求体中传入 tenant_id，租户身份由登录凭据决定',
            )
        try:
            body = QaAskStreamIn.model_validate(raw)
        except Exception as exc:
            raise _http_error(422, 'invalid_payload', '流式提问参数格式不合法') from exc

        # 开流前校验（使 422/404/409/503 返回真实 HTTP 状态码）
        def _preflight() -> None:
            with session_factory() as session:
                qa_svc.validate_qa_stream_request(
                    session,
                    tid,
                    body.question,
                    policy_id=body.policy_id,
                    session_id=body.session_id,
                    profile_id=body.profile_id,
                    attachment_ids=body.attachment_ids,
                    replace_record_id=body.replace_record_id,
                    actor=actor,
                )

        try:
            await run_in_threadpool(_preflight)
        except EnterpriseServiceError as exc:
            raise _http_error(exc.status_code, exc.code, exc.message) from exc

        cancel_event = threading.Event()
        event_queue: queue.Queue = queue.Queue()

        def _producer() -> None:
            stream_iter = None
            session = session_factory()
            try:
                stream_iter = qa_svc.ask_policy_qa_stream(
                    session,
                    tid,
                    body.question,
                    policy_id=body.policy_id,
                    session_id=body.session_id,
                    profile_id=body.profile_id,
                    history_turns=body.history_turns,
                    attachment_ids=body.attachment_ids,
                    replace_record_id=body.replace_record_id,
                    enable_react=body.enable_react,
                    actor=actor,
                    cancel_event=cancel_event,
                )
                for item in stream_iter:
                    if cancel_event.is_set():
                        break
                    event_queue.put(('event', item))
            except EnterpriseServiceError as exc:
                session.rollback()
                if not cancel_event.is_set():
                    event_queue.put(('error', {'code': exc.code, 'message': exc.message}))
            except Exception as exc:
                session.rollback()
                if not cancel_event.is_set():
                    event_queue.put(('error', {'code': 'stream_internal_error', 'message': f'问答流异常：{type(exc).__name__}'}))
            finally:
                if stream_iter is not None and callable(getattr(stream_iter, 'close', None)):
                    try:
                        stream_iter.close()
                    except Exception:
                        pass
                try:
                    if session.in_transaction():
                        session.rollback()
                except Exception:
                    pass
                session.close()
                event_queue.put(('end', None))

        worker = threading.Thread(target=_producer, daemon=True)
        worker.start()

        async def _event_stream():
            try:
                while True:
                    if await request.is_disconnected():
                        cancel_event.set()
                        break
                    try:
                        kind, payload = event_queue.get_nowait()
                    except queue.Empty:
                        await asyncio.sleep(0.02)
                        continue
                    if kind == 'event':
                        yield _format_sse(payload['event'], payload['data'])
                        if payload['event'] in ('done', 'error'):
                            break
                    elif kind == 'error':
                        yield _format_sse('error', payload)
                        break
                    else:
                        break
            finally:
                cancel_event.set()

        return StreamingResponse(
            _event_stream(),
            media_type='text/event-stream',
            headers={
                'Cache-Control': 'no-cache',
                'Connection': 'keep-alive',
                'X-Accel-Buffering': 'no',
            },
        )

    @router.get('/records', response_model=QaRecordListOut)
    def list_records(
        request: Request,
        policy_id: Optional[str] = None,
        session_id: Optional[int] = None,
        profile_id: Optional[int] = None,
        question_type: Optional[str] = None,
        refused: Optional[bool] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                return qa_svc.list_qa_records(
                    session,
                    tid,
                    policy_id=policy_id,
                    session_id=session_id,
                    profile_id=profile_id,
                    question_type=question_type,
                    refused=refused,
                )
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.get('/records/{record_id}', response_model=QaRecordOut)
    def get_record(
        record_id: int,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                return qa_svc.get_qa_record(session, tid, record_id)
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.delete('/records/{record_id}', response_model=QaRecordDeleteOut)
    def delete_record(
        record_id: int,
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                result = qa_svc.delete_qa_record(session, tid, record_id, actor=actor)
                session.commit()
                qa_svc.flush_pending_attachment_deletes(session)
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.delete('/sessions', response_model=QaSessionClearOut)
    def clear_session(
        request: Request,
        policy_id: Optional[str] = None,
        session_id: Optional[int] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        with session_factory() as session:
            try:
                result = qa_svc.clear_qa_session(
                    session, tid, policy_id=policy_id, session_id=session_id, actor=actor,
                )
                session.commit()
                qa_svc.flush_pending_attachment_deletes(session)
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    return router
