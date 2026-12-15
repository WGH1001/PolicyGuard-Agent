# -*- coding: utf-8 -*-
"""T23 · 审计日志查询路由：GET /api/audit/logs（管理员专属）。

数据源：audit_logs 表（T19 建；写入口 = 各端点 record_audit + main.py
审计 middleware 对 POST/PUT/DELETE /api/* 自动埋点）。
"""
from datetime import datetime
import csv
import io
from typing import Optional
from urllib.parse import quote as url_quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import case, func

from backend import auth as auth_mod
from backend.models import AuditLog, HttpTrafficLog
from backend.schemas import (
    AuditLogOut,
    TrafficLogListOut,
    TrafficLogOut,
    TrafficLogSummaryOut,
)

_CSV_FORMULA_PREFIXES = ('=', '+', '-', '@')
_AUDIT_CATEGORY_LABELS = {
    'user_operation': '用户操作',
    'permission_change': '权限分配',
    'approval_action': '行为审批',
    'other_feature': '其他功能',
}


def _sanitize_csv_cell(val) -> str:
    """CSV 公式注入防护：单元格值以 = + - @ 开头时前置制表符 \\t。"""
    if val is None:
        return ''
    text = str(val)
    if text and (text[0] in _CSV_FORMULA_PREFIXES or text.lstrip()[:1] in _CSV_FORMULA_PREFIXES):
        return '\t' + text
    return text


def _format_csv_line(cells: list) -> str:
    """将单行单元格列表序列化为标准 CRLF CSV 行字符串。"""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\r\n')
    writer.writerow([_sanitize_csv_cell(c) for c in cells])
    return buf.getvalue()


def _parse_iso_date_bound(raw: Optional[str], is_end: bool = False) -> Optional[datetime]:
    """解析 YYYY-MM-DD 或 ISO 时间字符串为 naive datetime；格式非法抛 422。"""
    if raw is None or not str(raw).strip():
        return None
    s = str(raw).strip()
    try:
        if len(s) == 10 and s[4] == '-' and s[7] == '-':
            dt = datetime.fromisoformat(s)
            if is_end:
                dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
            return dt
        if s.endswith('Z') or s.endswith('z'):
            s = s[:-1]
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.replace(tzinfo=None)
        return dt
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"日期筛选参数格式非法（请使用 YYYY-MM-DD 或 ISO 时间格式）：{raw}",
        ) from exc


def create_audit_router(session_factory) -> APIRouter:
    """构建审计查询路由（依赖注入版）。"""
    router = APIRouter(prefix='/api/audit', tags=['audit'])

    def _resolve_category(row: AuditLog) -> str:
        cat = (getattr(row, 'category', None) or '').strip()
        if cat in _AUDIT_CATEGORY_LABELS:
            return cat
        return auth_mod.classify_audit_category(row.action, row.target)

    def _validate_category(category: Optional[str]) -> Optional[str]:
        if category is None or not category.strip():
            return None
        cleaned = category.strip()
        if cleaned not in _AUDIT_CATEGORY_LABELS:
            raise HTTPException(
                status_code=422,
                detail=f"不支持的日志分类：{cleaned}",
            )
        return cleaned

    def _log_to_out(row: AuditLog) -> AuditLogOut:
        created_iso = (
            row.created_at.isoformat()
            if getattr(row, 'created_at', None) is not None
            else None
        )
        return AuditLogOut(
            id=row.id,
            user_name=row.user_name,
            role=row.role,
            tenant_id=row.tenant_id,
            category=_resolve_category(row),
            action=row.action,
            target=row.target,
            detail=row.detail,
            created_at=created_iso,
        )

    def _traffic_to_out(row: HttpTrafficLog) -> TrafficLogOut:
        created_iso = (
            row.created_at.isoformat()
            if getattr(row, 'created_at', None) is not None
            else None
        )
        return TrafficLogOut(
            id=row.id,
            method=row.method,
            path=row.path,
            query_redacted=row.query_redacted,
            status_code=int(row.status_code),
            latency_ms=int(row.latency_ms or 0),
            request_bytes=int(row.request_bytes or 0),
            response_bytes=int(row.response_bytes or 0),
            client_ip_masked=row.client_ip_masked,
            user_agent=row.user_agent,
            user_name=row.user_name,
            role=row.role,
            tenant_id=row.tenant_id,
            created_at=created_iso,
        )

    def _apply_traffic_filters(query, method, path_prefix, status_code, tenant_id, dt_from, dt_to):
        if method is not None and method.strip():
            query = query.filter(HttpTrafficLog.method == method.strip().upper())
        if path_prefix is not None and path_prefix.strip():
            query = query.filter(HttpTrafficLog.path.like(f'{path_prefix.strip()}%'))
        if status_code is not None:
            query = query.filter(HttpTrafficLog.status_code == int(status_code))
        if tenant_id is not None:
            query = query.filter(HttpTrafficLog.tenant_id == int(tenant_id))
        if dt_from is not None:
            query = query.filter(HttpTrafficLog.created_at >= dt_from)
        if dt_to is not None:
            query = query.filter(HttpTrafficLog.created_at <= dt_to)
        return query

    @router.get('/logs')
    def list_audit_logs(user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
                        user_name: str = None, action: str = None,
                        category: str = None,
                        tenant_id: int = None, page: int = 1, page_size: int = 20):
        """审计日志分页查询（管理员专属，支持五分类中 4 类业务审计过滤）。"""
        auth_mod.require_admin(user_payload)
        cat_filter = _validate_category(category)

        if page < 1 or page_size < 1 or page_size > 100:
            raise HTTPException(
                status_code=422,
                detail='分页参数非法：要求 page >= 1 且 1 <= page_size <= 100',
            )

        session = session_factory()
        try:
            query = session.query(AuditLog)
            if user_name is not None and user_name.strip():
                query = query.filter(AuditLog.user_name == user_name.strip())
            if action is not None and action.strip():
                query = query.filter(AuditLog.action == action.strip())
            if tenant_id is not None:
                query = query.filter(AuditLog.tenant_id == tenant_id)

            offset = (page - 1) * page_size
            if cat_filter is not None:
                has_null = query.filter(AuditLog.category.is_(None)).first() is not None
                if has_null:
                    matched = [
                        r for r in query.order_by(AuditLog.id.desc()).all()
                        if _resolve_category(r) == cat_filter
                    ]
                    total = len(matched)
                    rows = matched[offset:offset + page_size]
                else:
                    query = query.filter(AuditLog.category == cat_filter)
                    total = query.count()
                    rows = (
                        query.order_by(AuditLog.id.desc())
                        .offset(offset)
                        .limit(page_size)
                        .all()
                    )
            else:
                total = query.count()
                rows = (
                    query.order_by(AuditLog.id.desc())
                    .offset(offset)
                    .limit(page_size)
                    .all()
                )
            return {
                'total': total,
                'items': [_log_to_out(r) for r in rows],
            }
        finally:
            session.close()

    @router.get('/export.csv')
    def export_audit_logs_csv(
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
        user_name: str = None,
        action: str = None,
        category: str = None,
        tenant_id: int = None,
        date_from: str = None,
        date_to: str = None,
    ):
        """审计日志流式 CSV 导出（管理员专属，UTF-8-SIG + 公式注入防护）。"""
        auth_mod.require_admin(user_payload)
        cat_filter = _validate_category(category)

        dt_from = _parse_iso_date_bound(date_from, is_end=False)
        dt_to = _parse_iso_date_bound(date_to, is_end=True)
        if dt_from is not None and dt_to is not None and dt_from > dt_to:
            raise HTTPException(
                status_code=422,
                detail='起始日期 date_from 不能晚于结束日期 date_to',
            )

        def _stream_csv_rows():
            session = session_factory()
            try:
                query = session.query(AuditLog)
                if user_name is not None and user_name.strip():
                    query = query.filter(AuditLog.user_name == user_name.strip())
                if action is not None and action.strip():
                    query = query.filter(AuditLog.action == action.strip())
                if tenant_id is not None:
                    query = query.filter(AuditLog.tenant_id == tenant_id)
                if dt_from is not None:
                    query = query.filter(AuditLog.created_at >= dt_from)
                if dt_to is not None:
                    query = query.filter(AuditLog.created_at <= dt_to)

                header_line = _format_csv_line([
                    'ID', '时间', '日志分类', '用户', '角色', '租户', '动作', '目标', '详情',
                ])
                yield header_line.encode('utf-8-sig')

                for row in query.order_by(AuditLog.id.desc()).yield_per(200):
                    resolved_cat = _resolve_category(row)
                    if cat_filter is not None and resolved_cat != cat_filter:
                        continue
                    created_iso = (
                        row.created_at.isoformat()
                        if getattr(row, 'created_at', None) is not None
                        else ''
                    )
                    line = _format_csv_line([
                        row.id,
                        created_iso,
                        _AUDIT_CATEGORY_LABELS.get(resolved_cat, resolved_cat),
                        row.user_name or '',
                        row.role or '',
                        row.tenant_id if row.tenant_id is not None else '',
                        row.action or '',
                        row.target or '',
                        row.detail or '',
                    ])
                    yield line.encode('utf-8')
            finally:
                session.close()

        ts_str = datetime.now().strftime('%Y%m%d_%H%M%S')
        ascii_name = f"audit_logs_{ts_str}.csv"
        cn_name = f"审计日志_{ts_str}.csv"
        encoded_cn = url_quote(cn_name, safe='')
        content_disp = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded_cn}"

        return StreamingResponse(
            _stream_csv_rows(),
            media_type='text/csv; charset=utf-8',
            headers={'Content-Disposition': content_disp},
        )

    @router.get('/traffic-logs', response_model=TrafficLogListOut)
    def list_traffic_logs(
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
        method: str = None,
        path_prefix: str = None,
        status_code: int = None,
        tenant_id: int = None,
        date_from: str = None,
        date_to: str = None,
        page: int = 1,
        page_size: int = 20,
    ):
        """API 流量日志分页查询与统计摘要（管理员专属）。"""
        auth_mod.require_admin(user_payload)
        if page < 1 or page_size < 1 or page_size > 100:
            raise HTTPException(
                status_code=422,
                detail='分页参数非法：要求 page >= 1 且 1 <= page_size <= 100',
            )
        dt_from = _parse_iso_date_bound(date_from, is_end=False)
        dt_to = _parse_iso_date_bound(date_to, is_end=True)
        if dt_from is not None and dt_to is not None and dt_from > dt_to:
            raise HTTPException(
                status_code=422,
                detail='起始日期 date_from 不能晚于结束日期 date_to',
            )

        session = session_factory()
        try:
            base_query = _apply_traffic_filters(
                session.query(HttpTrafficLog),
                method, path_prefix, status_code, tenant_id, dt_from, dt_to,
            )
            agg_query = _apply_traffic_filters(
                session.query(
                    func.count(HttpTrafficLog.id),
                    func.sum(case((HttpTrafficLog.status_code >= 400, 1), else_=0)),
                    func.avg(HttpTrafficLog.latency_ms),
                    func.sum(HttpTrafficLog.response_bytes),
                ),
                method, path_prefix, status_code, tenant_id, dt_from, dt_to,
            )
            total_cnt, err_cnt, avg_lat, sum_bytes = agg_query.one()
            total_int = int(total_cnt or 0)
            summary = TrafficLogSummaryOut(
                total_requests=total_int,
                error_requests=int(err_cnt or 0),
                avg_latency_ms=round(float(avg_lat or 0.0), 1),
                total_response_bytes=int(sum_bytes or 0),
            )
            offset = (page - 1) * page_size
            rows = (
                base_query.order_by(HttpTrafficLog.id.desc())
                .offset(offset)
                .limit(page_size)
                .all()
            )
            return TrafficLogListOut(
                total=total_int,
                summary=summary,
                items=[_traffic_to_out(r) for r in rows],
            )
        finally:
            session.close()

    @router.get('/traffic-export.csv')
    def export_traffic_logs_csv(
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
        method: str = None,
        path_prefix: str = None,
        status_code: int = None,
        tenant_id: int = None,
        date_from: str = None,
        date_to: str = None,
    ):
        """API 流量日志流式 CSV 导出（管理员专属，UTF-8-SIG + 公式注入防护）。"""
        auth_mod.require_admin(user_payload)
        dt_from = _parse_iso_date_bound(date_from, is_end=False)
        dt_to = _parse_iso_date_bound(date_to, is_end=True)
        if dt_from is not None and dt_to is not None and dt_from > dt_to:
            raise HTTPException(
                status_code=422,
                detail='起始日期 date_from 不能晚于结束日期 date_to',
            )

        def _stream_traffic_rows():
            session = session_factory()
            try:
                query = _apply_traffic_filters(
                    session.query(HttpTrafficLog),
                    method, path_prefix, status_code, tenant_id, dt_from, dt_to,
                )
                header_line = _format_csv_line([
                    'ID', '时间', '方法', '路径', '脱敏参数', '状态码',
                    '耗时(ms)', '请求字节', '响应字节', '来源IP(脱敏)',
                    '用户', '角色', '租户', 'User-Agent',
                ])
                yield header_line.encode('utf-8-sig')
                for row in query.order_by(HttpTrafficLog.id.desc()).yield_per(200):
                    created_iso = (
                        row.created_at.isoformat()
                        if getattr(row, 'created_at', None) is not None
                        else ''
                    )
                    line = _format_csv_line([
                        row.id,
                        created_iso,
                        row.method or '',
                        row.path or '',
                        row.query_redacted or '',
                        row.status_code,
                        row.latency_ms or 0,
                        row.request_bytes or 0,
                        row.response_bytes or 0,
                        row.client_ip_masked or '',
                        row.user_name or '',
                        row.role or '',
                        row.tenant_id if row.tenant_id is not None else '',
                        row.user_agent or '',
                    ])
                    yield line.encode('utf-8')
            finally:
                session.close()

        ts_str = datetime.now().strftime('%Y%m%d_%H%M%S')
        ascii_name = f"traffic_logs_{ts_str}.csv"
        cn_name = f"流量日志_{ts_str}.csv"
        encoded_cn = url_quote(cn_name, safe='')
        content_disp = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded_cn}"

        return StreamingResponse(
            _stream_traffic_rows(),
            media_type='text/csv; charset=utf-8',
            headers={'Content-Disposition': content_disp},
        )

    return router