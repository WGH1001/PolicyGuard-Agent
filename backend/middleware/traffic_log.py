# -*- coding: utf-8 -*-
"""C8.5a · 纯 ASGI HTTP 流量日志中间件。

硬约束：
1. 直接实现纯 ASGI __call__(scope, receive, send)，严禁使用 BaseHTTPMiddleware；
2. 仅记录 /api/ 请求，跳过 /api/health*、非 /api/ 静态资源、WebSocket 与 OPTIONS；
3. 严禁读取或落库请求体、响应体、Authorization 头、Cookie、密码或 API Key；
4. Query 敏感键与来源 IP 末段均脱敏；
5. 响应结束后使用独立短会话 best-effort 写入 http_traffic_logs，失败仅 warning；
6. 超出 TRAFFIC_LOG_MAX_ROWS（默认 50000）按 id FIFO 裁剪旧行。
"""
from __future__ import annotations

from datetime import datetime
import logging
import os
import time
from typing import Optional

from sqlalchemy import func

from backend import auth as auth_mod
from backend.models import HttpTrafficLog
from core.platform_security import extract_client_ip, mask_ip, redact_query_string

logger = logging.getLogger(__name__)

_DEFAULT_MAX_ROWS = 50000


def _read_max_rows() -> int:
    raw = os.environ.get('TRAFFIC_LOG_MAX_ROWS', '').strip()
    if not raw:
        return _DEFAULT_MAX_ROWS
    try:
        val = int(raw)
        return max(1, val)
    except ValueError:
        return _DEFAULT_MAX_ROWS


def _should_log_request(method: str, path: str) -> bool:
    if not path.startswith('/api/'):
        return False
    if path == '/api/health' or path.startswith('/api/health/'):
        return False
    if method == 'OPTIONS':
        return False
    return True


def _safe_int(raw: Optional[str]) -> int:
    if not raw:
        return 0
    try:
        val = int(str(raw).strip())
        return val if val >= 0 else 0
    except ValueError:
        return 0


def _prune_fifo(session, max_rows: int) -> None:
    total = int(session.query(func.count(HttpTrafficLog.id)).scalar() or 0)
    if total <= max_rows:
        return
    cutoff_id = (
        session.query(HttpTrafficLog.id)
        .order_by(HttpTrafficLog.id.desc())
        .offset(max_rows - 1)
        .limit(1)
        .scalar()
    )
    if cutoff_id is not None:
        (
            session.query(HttpTrafficLog)
            .filter(HttpTrafficLog.id < cutoff_id)
            .delete(synchronize_session=False)
        )


def _persist_traffic_log(session_factory, row_data: dict) -> None:
    session = session_factory()
    try:
        session.add(HttpTrafficLog(**row_data))
        session.flush()
        _prune_fifo(session, _read_max_rows())
        session.commit()
    except Exception as exc:
        try:
            session.rollback()
        except Exception:
            pass
        logger.warning('写入 HTTP 流量日志失败（已降级忽略）：%s', type(exc).__name__)
    finally:
        try:
            session.close()
        except Exception:
            pass


class TrafficLogMiddleware:
    """纯 ASGI 流量日志中间件。"""

    def __init__(self, app, session_factory):
        self.app = app
        self.session_factory = session_factory

    async def __call__(self, scope, receive, send):
        if scope.get('type') != 'http':
            await self.app(scope, receive, send)
            return

        method = str(scope.get('method') or 'GET').upper()[:16]
        path = str(scope.get('path') or '')
        if not _should_log_request(method, path):
            await self.app(scope, receive, send)
            return

        raw_headers = scope.get('headers') or []
        header_map: dict[str, str] = {}
        for k, v in raw_headers:
            try:
                key = k.decode('latin-1').lower()
                if key in ('content-length', 'authorization', 'x-forwarded-for', 'user-agent'):
                    header_map[key] = v.decode('latin-1', errors='replace')
            except Exception:
                continue

        client_tuple = scope.get('client')
        fallback_host = str(client_tuple[0]) if isinstance(client_tuple, (tuple, list)) and client_tuple else ''
        raw_ip = extract_client_ip(header_map, fallback_host)
        ip_masked = mask_ip(raw_ip)

        raw_qs = ''
        qs_bytes = scope.get('query_string')
        if isinstance(qs_bytes, (bytes, bytearray)) and qs_bytes:
            raw_qs = bytes(qs_bytes).decode('latin-1', errors='replace')
        query_redacted = redact_query_string(raw_qs)

        auth_header = header_map.get('authorization', '')
        user_name = None
        role = None
        tenant_id = None
        if auth_header.lower().startswith('bearer '):
            try:
                payload = auth_mod.verify_token(auth_header[7:].strip())
                if isinstance(payload, dict):
                    sub = payload.get('sub')
                    if sub:
                        user_name = str(sub)[:64]
                    if payload.get('role'):
                        role = str(payload.get('role'))[:16]
                    raw_tid = payload.get('tenant_id')
                    if raw_tid is not None:
                        tenant_id = int(raw_tid)
            except Exception:
                pass

        request_bytes = _safe_int(header_map.get('content-length'))
        user_agent = (header_map.get('user-agent') or '').strip()[:256] or None

        status_code = 500
        response_bytes = 0
        resp_content_len: Optional[int] = None
        started = time.perf_counter()

        async def _send_wrapper(message):
            nonlocal status_code, response_bytes, resp_content_len
            msg_type = message.get('type')
            if msg_type == 'http.response.start':
                status_code = int(message.get('status') or 0)
                for hk, hv in message.get('headers') or []:
                    if hk.lower() == b'content-length':
                        resp_content_len = _safe_int(hv.decode('latin-1', errors='replace'))
                        break
            elif msg_type == 'http.response.body':
                chunk = message.get('body') or b''
                response_bytes += len(chunk)
            await send(message)

        try:
            await self.app(scope, receive, _send_wrapper)
        finally:
            latency_ms = max(0, int((time.perf_counter() - started) * 1000))
            final_resp_bytes = response_bytes if response_bytes > 0 else (resp_content_len or 0)
            _persist_traffic_log(
                self.session_factory,
                {
                    'method': method,
                    'path': path[:256],
                    'query_redacted': query_redacted or None,
                    'status_code': status_code,
                    'latency_ms': latency_ms,
                    'request_bytes': request_bytes,
                    'response_bytes': final_resp_bytes,
                    'client_ip_masked': ip_masked or None,
                    'user_agent': user_agent,
                    'user_name': user_name,
                    'role': role,
                    'tenant_id': tenant_id,
                    'created_at': datetime.now(),
                },
            )
