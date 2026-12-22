# -*- coding: utf-8 -*-
"""C4 政策匹配与雷达统计路由。

铁律：
- tenant_id 一律取自 Bearer token；query/body 出现 tenant_id 返回 422 tenant_id_not_allowed；
- 跨租户 profile_id 返回 404 enterprise_not_found；
- 无激活企业返回 404 no_active_enterprise；未确认画像返回 409 profile_not_confirmed；
- score / score_breakdown 使用定点 Decimal 字符串序列化，严禁 float 误差。
"""
from __future__ import annotations

from datetime import date
from typing import Iterator, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from backend import auth as auth_mod
from backend.schemas import MatchResponseOut, MatchSummaryOut
from backend.services import match_export as export_svc
from backend.services import matching as match_svc
from backend.services.enterprise import EnterpriseServiceError

_STREAM_CHUNK_SIZE = 65536


def _iter_bytes(data: bytes, chunk_size: int = _STREAM_CHUNK_SIZE) -> Iterator[bytes]:
    for offset in range(0, len(data), chunk_size):
        yield data[offset:offset + chunk_size]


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


def _parse_as_of(raw: Optional[str]) -> Optional[date]:
    if raw is None or not str(raw).strip():
        return None
    cleaned = str(raw).strip()
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise _http_error(422, 'invalid_date', '基准日格式非法，请使用 YYYY-MM-DD') from exc


def create_matches_router(session_factory) -> APIRouter:
    """构建 /api/matches 路由（依赖注入 session_factory）。"""
    router = APIRouter(prefix='/api/matches', tags=['matches'])

    @router.get('/summary', response_model=MatchSummaryOut)
    def get_match_summary(
        request: Request,
        as_of: Optional[str] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        ref_date = _parse_as_of(as_of)
        with session_factory() as session:
            try:
                return match_svc.get_match_summary(session, tid, as_of=ref_date)
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/refresh', response_model=MatchResponseOut)
    async def refresh_matches(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)

        body: dict = {}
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
            body = parsed

        raw_pid = body.get('profile_id')
        profile_id: Optional[int] = None
        if raw_pid is not None and str(raw_pid).strip() != '':
            try:
                profile_id = int(raw_pid)
            except (TypeError, ValueError) as exc:
                raise _http_error(422, 'invalid_profile_id', '画像参数必须为整数') from exc

        ref_date = _parse_as_of(body.get('as_of'))
        include_closed = bool(body.get('include_closed', False))

        with session_factory() as session:
            try:
                result = match_svc.refresh_matches(
                    session,
                    tid,
                    profile_id=profile_id,
                    as_of=ref_date,
                    include_closed=include_closed,
                    actor=actor,
                )
                session.commit()
                return result
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    @router.post('/export')
    async def export_matches(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)

        content_type = (request.headers.get('content-type') or '').split(';', 1)[0].strip().lower()
        raw_bytes = await request.body()
        body: dict = {}
        if content_type != 'application/json':
            if raw_bytes.strip() or content_type:
                raise _http_error(415, 'unsupported_media_type', '仅接受 application/json 请求体')
        elif raw_bytes.strip():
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
            body = parsed

        raw_fmt = body.get('format', 'docx')
        if raw_fmt is None:
            raw_fmt = 'docx'
        if not isinstance(raw_fmt, str):
            raise _http_error(422, 'invalid_format', '导出格式仅支持 docx 或 csv')

        raw_pid = body.get('profile_id')
        profile_id: Optional[int] = None
        if raw_pid is not None and str(raw_pid).strip() != '':
            if isinstance(raw_pid, bool):
                raise _http_error(422, 'invalid_profile_id', '画像参数必须为整数')
            try:
                profile_id = int(raw_pid)
            except (TypeError, ValueError) as exc:
                raise _http_error(422, 'invalid_profile_id', '画像参数必须为整数') from exc

        raw_as_of = body.get('as_of')
        if raw_as_of is not None and not isinstance(raw_as_of, str):
            raise _http_error(422, 'invalid_date', '基准日格式非法，请使用 YYYY-MM-DD')
        ref_date = _parse_as_of(raw_as_of)

        raw_applicable = body.get('applicable_only', True)
        if not isinstance(raw_applicable, bool):
            raise _http_error(422, 'invalid_applicable_only', 'applicable_only 必须为布尔值')

        raw_tiers = body.get('tiers')
        if raw_tiers is not None and not isinstance(raw_tiers, list):
            raise _http_error(422, 'invalid_tier', '匹配档位必须为数组')

        raw_pids = body.get('policy_ids')
        if raw_pids is not None and not isinstance(raw_pids, list):
            raise _http_error(422, 'invalid_policy_ids', 'policy_ids 必须为数组')

        raw_kw = body.get('keyword')
        if raw_kw is not None and not isinstance(raw_kw, str):
            raise _http_error(422, 'invalid_keyword', '关键词必须为字符串')

        with session_factory() as session:
            try:
                result = export_svc.export_enterprise_matches(
                    session,
                    tid,
                    fmt=raw_fmt,
                    profile_id=profile_id,
                    as_of=ref_date,
                    applicable_only=raw_applicable,
                    tiers=raw_tiers,
                    policy_ids=raw_pids,
                    keyword=raw_kw,
                    actor=actor,
                )
                session.commit()
            except EnterpriseServiceError as exc:
                session.rollback()
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

        return StreamingResponse(
            _iter_bytes(result['content']),
            media_type=result['media_type'],
            headers={
                'Content-Disposition': result['content_disposition'],
                'X-Export-Count': str(result['export_count']),
                'Cache-Control': 'no-store',
            },
        )

    @router.get('', response_model=MatchResponseOut)
    def query_matches(
        request: Request,
        profile_id: Optional[int] = None,
        as_of: Optional[str] = None,
        include_closed: bool = False,
        tier: Optional[str] = None,
        keyword: Optional[str] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        _actor, tid = _require_tenant_actor(user_payload)
        _assert_no_query_tenant_id(request)
        ref_date = _parse_as_of(as_of)
        if tier is not None and tier not in ('', 'strong', 'possible', 'low'):
            raise _http_error(422, 'invalid_tier', '分档筛选仅支持 strong / possible / low')
        with session_factory() as session:
            try:
                return match_svc.query_matches(
                    session,
                    tid,
                    profile_id=profile_id,
                    as_of=ref_date,
                    include_closed=include_closed,
                    tier=tier or None,
                    keyword=keyword,
                )
            except EnterpriseServiceError as exc:
                raise _http_error(exc.status_code, exc.code, exc.message) from exc

    return router
