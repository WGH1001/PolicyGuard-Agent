# -*- coding: utf-8 -*-
"""C6 · 可溯源政策问答路由（F7，含轻量下拉列表、非阻塞提问与留痕查询）。"""
from __future__ import annotations

import asyncio
import json
import queue
import threading
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from backend import auth as auth_mod
from backend.schemas import QaAskIn, QaAskStreamIn, QaPolicyOptionOut, QaRecordListOut, QaRecordOut
from backend.services import qa as qa_svc
from backend.services.enterprise import EnterpriseServiceError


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
                        profile_id=body.profile_id,
                        history_turns=body.history_turns,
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

        # 开流前校验（使 422/404/409/503 返回真实 HTTP 状态码，0-Token 拒答放行进流）
        def _preflight() -> None:
            with session_factory() as session:
                qa_svc.validate_qa_stream_request(
                    session,
                    tid,
                    body.question,
                    policy_id=body.policy_id,
                    profile_id=body.profile_id,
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
                    profile_id=body.profile_id,
                    history_turns=body.history_turns,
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

    return router
