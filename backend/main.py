# -*- coding: utf-8 -*-
"""策衡（PolicyGuard）v0 FastAPI 入口。

C0 只保留基座：登录/用户/租户/审计/改密/模型配置 + 健康检查 + SPA 静态托管。
政策库、画像、匹配、解读、问答、台账、日历等业务路由在 C1 起挂载。
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend import auth as auth_mod
from backend.database import get_session_factory, init_db
from backend.version import APP_VERSION

DIST_DIR = Path(__file__).resolve().parent.parent / 'frontend' / 'dist'
_BASE_CORS_ORIGINS = [
    'http://localhost:5173', 'http://127.0.0.1:5173',
    'http://localhost:8020', 'http://127.0.0.1:8020',
    'http://localhost:8084', 'http://127.0.0.1:8084',
]
_CORS_ORIGINS = list(_BASE_CORS_ORIGINS)


def parse_cors_origins(env_value: str | None = None) -> list[str]:
    """合并基础白名单与 CORS_ORIGINS 环境变量（严禁放行 * 通配）。"""
    raw = os.environ.get('CORS_ORIGINS', '') if env_value is None else env_value
    merged: list[str] = []
    seen: set[str] = set()
    for origin in _BASE_CORS_ORIGINS:
        if origin not in seen:
            seen.add(origin)
            merged.append(origin)
    for part in str(raw or '').split(','):
        cleaned = part.strip().rstrip('/')
        if not cleaned or cleaned == '*' or '*' in cleaned:
            continue
        if not cleaned.startswith(('http://', 'https://')):
            continue
        if cleaned not in seen:
            seen.add(cleaned)
            merged.append(cleaned)
    return merged
_RESERVED_PREFIXES = ('api/', 'docs/', 'redoc/')
_RESERVED_EXACT = {'api', 'docs', 'redoc', 'openapi.json'}


def create_app(session_factory=None, worker=None, auto_init_db: bool = True) -> FastAPI:
    """工厂；worker 参数仅为兼容旧测试签名，C0 不再启动合同任务队列。"""
    session_factory = session_factory or get_session_factory()

    _ead = os.environ.get('ENABLE_API_DOCS', '').strip().lower()
    _dbg = os.environ.get('DEBUG', '').strip().lower()
    _enable_docs = (_ead not in ('0', 'false', 'no')) if _ead else (_dbg not in ('0', 'false', 'no'))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if auto_init_db:
            init_db()

        stop_event = asyncio.Event()
        sched_task: asyncio.Task | None = None
        sched_enabled = os.environ.get('DISCOVERY_SCHEDULE_ENABLED', '0').strip().lower() in (
            '1', 'true', 'yes',
        )
        if sched_enabled:
            from backend.services.policy_discovery import run_scheduled_patrol

            try:
                hours = float(os.environ.get('DISCOVERY_SCHEDULE_INTERVAL_HOURS', '24') or '24')
            except (TypeError, ValueError):
                hours = 24.0
            wait_secs = max(60.0, hours * 3600.0)
            sched_logger = logging.getLogger(__name__)

            async def _patrol_loop() -> None:
                while not stop_event.is_set():
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=wait_secs)
                        break
                    except asyncio.TimeoutError:
                        pass
                    try:
                        await asyncio.to_thread(run_scheduled_patrol, session_factory)
                    except Exception as exc:
                        sched_logger.warning('scheduled discovery patrol error: %s', type(exc).__name__)

            sched_task = asyncio.create_task(_patrol_loop())

        try:
            yield
        finally:
            stop_event.set()
            if sched_task is not None and not sched_task.done():
                sched_task.cancel()
                await asyncio.gather(sched_task, return_exceptions=True)

    app = FastAPI(
        title='策衡 PolicyGuard API',
        version=APP_VERSION,
        lifespan=lifespan,
        **({} if _enable_docs else {
            'docs_url': None, 'redoc_url': None, 'openapi_url': None,
        }),
    )
    app.state.session_factory = session_factory
    app.add_middleware(
        CORSMiddleware,
        allow_origins=parse_cors_origins(),
        allow_credentials=True,
        allow_methods=['*'],
        allow_headers=['*'],
    )

    from backend.middleware.traffic_log import TrafficLogMiddleware
    from backend.routers.audit import create_audit_router
    from backend.routers.auth import create_auth_router
    from backend.routers.calendar import create_calendar_router
    from backend.routers.dictionaries import create_dictionaries_router
    from backend.routers.enterprises import create_enterprises_router
    from backend.routers.handouts import create_handouts_router
    from backend.routers.interpretations import create_interpretations_router
    from backend.routers.matches import create_matches_router
    from backend.routers.model_config import create_model_config_router
    from backend.routers.notifications import create_notifications_router
    from backend.routers.platform import create_platform_router
    from backend.routers.policies import create_policies_router
    from backend.routers.profiles import create_profiles_router
    from backend.routers.qa import create_qa_router
    from backend.routers.reviews import create_reviews_router
    from backend.routers.search import create_search_router
    from backend.routers.self_checks import create_self_checks_router
    from backend.routers.sources import create_sources_router
    from backend.routers.watchlist import create_watchlist_router

    app.include_router(create_auth_router(session_factory))
    app.include_router(create_audit_router(session_factory))
    app.include_router(create_model_config_router(session_factory))
    app.include_router(create_platform_router(session_factory))
    app.include_router(create_notifications_router(session_factory))
    app.include_router(create_dictionaries_router(session_factory))
    app.include_router(create_search_router(session_factory))
    app.include_router(create_enterprises_router(session_factory))
    app.include_router(create_profiles_router(session_factory))
    app.include_router(create_matches_router(session_factory))
    # 关键顺序：policies 静态/维护路由必须注册在 interpretations (/{policy_id}) 之前
    app.include_router(create_policies_router(session_factory))
    app.include_router(create_interpretations_router(session_factory))
    app.include_router(create_sources_router(session_factory))
    app.include_router(create_reviews_router(session_factory))
    app.include_router(create_self_checks_router(session_factory))
    app.include_router(create_qa_router(session_factory))
    app.include_router(create_watchlist_router(session_factory))
    app.include_router(create_calendar_router(session_factory))
    app.include_router(create_handouts_router(session_factory))

    from fastapi import Request as _Request

    @app.middleware('http')
    async def audit_write_operations(request: _Request, call_next):
        response = await call_next(request)
        try:
            if request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and \
                    request.url.path.startswith('/api/') and \
                    not request.url.path.startswith(('/api/auth/login', '/api/auth/sso')):
                payload = auth_mod.verify_token(
                    (request.headers.get('authorization') or '')[7:].strip()
                    if (request.headers.get('authorization') or '').lower().startswith('bearer ')
                    else ''
                )
                auth_mod.record_audit(
                    session_factory,
                    user_name=(payload or {}).get('sub', 'anonymous'),
                    role=(payload or {}).get('role', 'anonymous'),
                    tenant_id=(payload or {}).get('tenant_id'),
                    action=f'{request.method} {request.url.path}',
                    target=request.url.path,
                    detail=f'HTTP {response.status_code}',
                )
        except Exception:
            pass
        return response

    _REQID_RE = re.compile(r'^[A-Za-z0-9_-]{8,64}$')

    @app.middleware('http')
    async def request_id_and_security_headers(request: _Request, call_next):
        rid = request.headers.get('x-request-id', '')
        if not _REQID_RE.fullmatch(rid or ''):
            rid = uuid.uuid4().hex
        response = await call_next(request)
        response.headers['X-Request-ID'] = rid
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'
        frame_ancestors = os.environ.get('FRAME_ANCESTORS', '').strip()
        if frame_ancestors:
            response.headers['Content-Security-Policy'] = f'frame-ancestors {frame_ancestors}'
        return response

    @app.get('/api/health')
    def health():
        return {'status': 'ok', 'service': 'policyguard-agent', 'version': APP_VERSION}

    @app.get('/api/health/ready')
    def health_ready():
        """就绪探针：DB 实测连接 + Redis（未配置时如实报 in_memory）。"""
        from sqlalchemy import text

        from backend import cache as _cache

        checks = {}
        try:
            session = session_factory()
            session.execute(text('SELECT 1'))
            session.close()
            checks['database'] = 'ok'
        except Exception as exc:
            checks['database'] = f'error: {type(exc).__name__}'
        try:
            redis_client = _cache.get_redis()
            checks['redis'] = 'in_memory' if redis_client is None else ('ok' if redis_client.ping() else 'error')
        except Exception as exc:
            checks['redis'] = f'error: {type(exc).__name__}'
        if not all(value in ('ok', 'in_memory') for value in checks.values()):
            raise HTTPException(status_code=503, detail={'status': 'not_ready', 'checks': checks})
        return {'status': 'ready', 'checks': checks, 'version': APP_VERSION}

    @app.get('/api/agent/manifest')
    def agent_manifest():
        return {
            'name': '策衡（PolicyGuard）',
            'service': 'policyguard-agent',
            'version': APP_VERSION,
            'status': 'ok',
            'description': '企业政策资质预审智能体：画像、匹配、五段解读、自评、台账与日历',
            'capabilities': ['enterprise_profile', 'policy_match', 'interpretation',
                             'citation_gate', 'policy_qa', 'watchlist', 'calendar', 'handout'],
            'integration_modes': ['sso', 'embed', 'standalone'],
            'endpoints': {
                'health': '/api/health',
                'ready': '/api/health/ready',
                'manifest': '/api/agent/manifest',
                'sso': '/api/auth/sso',
                'docs': '/docs' if _enable_docs else None,
            },
        }

    @app.get('/api/config/ui')
    def get_ui_config():
        # 双锁控制：仅 ENABLE_DEMO_QUICK_LOGIN=1 且 DEBUG!=0 时才开放演示快捷填充
        enable_raw = os.environ.get('ENABLE_DEMO_QUICK_LOGIN', '0').strip().lower()
        debug_raw = os.environ.get('DEBUG', '1').strip().lower()
        demo_enabled = (
            enable_raw in ('1', 'true', 'yes', 'on')
            and debug_raw not in ('0', 'false', 'no', 'off')
        )
        if not demo_enabled:
            return {'show_demo_login': False, 'show_roadmap': False, 'demo_accounts': []}
        return {
            'show_demo_login': True,
            'show_roadmap': False,
            'demo_accounts': [
                {
                    'username': 'admin',
                    'display_name': '系统管理员',
                    'role': 'admin',
                    'role_label': '系统管理员',
                    'password': os.environ.get('POLICYGUARD_ADMIN_PASSWORD') or 'policyguard-dev-password',
                },
                {
                    'username': 'reviewer',
                    'display_name': '审核专员',
                    'role': 'reviewer',
                    'role_label': '审核用户',
                    'password': os.environ.get('POLICYGUARD_REVIEWER_PASSWORD') or 'policyguard-dev-password',
                },
                {
                    'username': 'reader',
                    'display_name': '业务用户',
                    'role': 'reader',
                    'role_label': '普通用户',
                    'password': os.environ.get('POLICYGUARD_READER_PASSWORD') or 'policyguard-dev-password',
                },
            ],
        }

    dist_dir = Path(DIST_DIR)
    index_file = dist_dir / 'index.html'
    if dist_dir.is_dir() and index_file.is_file():
        assets_dir = dist_dir / 'assets'
        if assets_dir.is_dir():
            app.mount('/assets', StaticFiles(directory=str(assets_dir)), name='frontend_assets')

        @app.get('/', include_in_schema=False)
        def serve_spa_root():
            return FileResponse(str(index_file))

        @app.get('/{full_path:path}', include_in_schema=False)
        def serve_spa_fallback(full_path: str):
            normalized = (full_path or '').lstrip('/')
            if normalized in _RESERVED_EXACT or normalized.startswith(_RESERVED_PREFIXES):
                raise HTTPException(status_code=404, detail='Not Found')
            candidate = (dist_dir / normalized).resolve()
            if candidate.is_relative_to(dist_dir.resolve()) and candidate.is_file():
                return FileResponse(str(candidate))
            return FileResponse(str(index_file))

    app.add_middleware(TrafficLogMiddleware, session_factory=session_factory)

    return app


app = create_app()
