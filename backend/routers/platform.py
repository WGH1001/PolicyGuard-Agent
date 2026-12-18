# -*- coding: utf-8 -*-
"""C8.5a · 平台品牌样式与安全策略路由：
- GET  /api/platform/branding          （公开：品牌/主题/登录开关/密码策略摘要）
- PUT  /api/platform/branding          （仅 admin：更新品牌标题/副标题/预设图标/主题）
- POST /api/platform/branding/logo     （仅 admin：上传 PNG/JPEG/WebP <=512KB，禁 SVG）
- GET  /api/platform/security-policy   （仅 admin：查询安全策略）
- PUT  /api/platform/security-policy   （仅 admin：更新密码复杂度与登录开关）
"""
from __future__ import annotations

import base64
import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import io
import json
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from backend import auth as auth_mod
from backend.models import LlmUsageLog, PlatformSetting, Tenant
from backend.schemas import (
    LlmUsageDailyItemOut,
    LlmUsageLogItemOut,
    LlmUsageLogListOut,
    LlmUsageModelItemOut,
    LlmUsageModuleItemOut,
    LlmUsageSummaryOut,
    LlmUsageTenantItemOut,
    ModelPricingDeleteOut,
    ModelPricingItemOut,
    ModelPricingListOut,
    ModelPricingUpsertIn,
    ModelPricingUpsertOut,
    PlatformBrandingOut,
    PlatformBrandingUpdateIn,
    SecurityPolicyOut,
    SecurityPolicyUpdateIn,
)
from backend.services.llm_usage import (
    USAGE_MODULE_LABELS,
    USAGE_PRICING_DISCLAIMER,
    delete_global_model_pricing,
    format_decimal_plain,
    get_merged_pricing_view,
    per_m_to_per_1k,
    upsert_global_model_pricing,
)
from core.llm_gateway import get_effective_pricing_catalog
from core.platform_security import (
    AGREEMENT_VERSION,
    build_password_policy_hint,
    normalize_password_policy,
    resolve_effective_security_flags,
)

MAX_LOGO_BYTES = 512 * 1024
MAX_LOGO_DIMENSION = 4096
THUMBNAIL_SIZE = (256, 256)
_ALLOWED_LOGO_PRESETS = ('shield', 'compass', 'seal', 'custom')
_ALLOWED_THEMES = ('light', 'slate', 'navy')
_ALLOWED_LOGO_FORMATS = ('PNG', 'JPEG', 'WEBP')
_ALLOWED_LOGO_MIMES = ('image/png', 'image/jpeg', 'image/jpg', 'image/webp')
_CSV_FORMULA_PREFIXES = ('=', '+', '-', '@')
_MAX_USAGE_EXPORT_ROWS = 10000


def _fmt_usage_cost(cost_sum: Decimal, priced_calls: int, places: str = '0.01') -> Optional[str]:
    if priced_calls <= 0:
        return None
    return format(cost_sum.quantize(Decimal(places), rounding=ROUND_HALF_UP), 'f')


def _sanitize_csv_cell(val: Any) -> str:
    if val is None:
        return ''
    text = str(val)
    if text and (text[0] in _CSV_FORMULA_PREFIXES or text.lstrip()[:1] in _CSV_FORMULA_PREFIXES):
        return '\t' + text
    return text


def _build_usage_base_query(
    session,
    *,
    admin_tenant_id: Optional[int],
    days: int,
    scope: str,
    tenant_id: Optional[int],
    module: Optional[str],
):
    q = session.query(LlmUsageLog)
    if tenant_id is not None:
        q = q.filter(LlmUsageLog.tenant_id == int(tenant_id))
    elif scope != 'all' and admin_tenant_id is not None:
        q = q.filter(LlmUsageLog.tenant_id == int(admin_tenant_id))
    if days > 0:
        cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=int(days))
        q = q.filter(LlmUsageLog.created_at >= cutoff)
    clean_mod = (module or '').strip().lower() or None
    if clean_mod:
        q = q.filter(LlmUsageLog.module == clean_mod)
    return q, clean_mod


def get_or_none_platform_settings(session) -> Optional[PlatformSetting]:
    return session.query(PlatformSetting).filter_by(id=1).first()


def _ensure_settings_row(session) -> PlatformSetting:
    row = get_or_none_platform_settings(session)
    if row is not None:
        return row
    row = PlatformSetting(
        id=1,
        brand_title='策衡',
        brand_subtitle='企业政策资质预审',
        brand_logo_preset='shield',
        brand_logo_data_url=None,
        brand_theme='light',
        password_min_length=8,
        password_require_upper=False,
        password_require_lower=False,
        password_require_digit=False,
        password_require_special=False,
        login_captcha_required=None,
        login_agreement_required=None,
        updated_at=datetime.now(),
    )
    session.add(row)
    session.flush()
    return row


def _build_branding_out(row: Optional[PlatformSetting]) -> PlatformBrandingOut:
    policy = normalize_password_policy(row)
    cap_req, agr_req = resolve_effective_security_flags(row)
    preset = getattr(row, 'brand_logo_preset', None) or 'shield'
    if preset not in _ALLOWED_LOGO_PRESETS:
        preset = 'shield'
    theme = getattr(row, 'brand_theme', None) or 'light'
    if theme not in _ALLOWED_THEMES:
        theme = 'light'
    return PlatformBrandingOut(
        brand_title=(getattr(row, 'brand_title', None) or '策衡').strip() or '策衡',
        brand_subtitle=(
            getattr(row, 'brand_subtitle', None)
            if row is not None and getattr(row, 'brand_subtitle', None) is not None
            else '企业政策资质预审'
        ),
        brand_logo_preset=preset,
        brand_logo_data_url=getattr(row, 'brand_logo_data_url', None),
        brand_theme=theme,
        captcha_required=cap_req,
        agreement_required=agr_req,
        agreement_version=AGREEMENT_VERSION,
        password_policy={
            **policy,
            'hint': build_password_policy_hint(policy),
        },
    )


def _build_security_policy_out(row: Optional[PlatformSetting]) -> SecurityPolicyOut:
    policy = normalize_password_policy(row)
    cap_eff, agr_eff = resolve_effective_security_flags(row)
    updated_at = getattr(row, 'updated_at', None)
    return SecurityPolicyOut(
        password_min_length=policy['min_length'],
        password_require_upper=policy['require_upper'],
        password_require_lower=policy['require_lower'],
        password_require_digit=policy['require_digit'],
        password_require_special=policy['require_special'],
        login_captcha_required=(
            bool(row.login_captcha_required)
            if row is not None and row.login_captcha_required is not None
            else None
        ),
        login_agreement_required=(
            bool(row.login_agreement_required)
            if row is not None and row.login_agreement_required is not None
            else None
        ),
        effective_captcha_required=cap_eff,
        effective_agreement_required=agr_eff,
        password_policy_hint=build_password_policy_hint(policy),
        updated_by=getattr(row, 'updated_by', None) if row is not None else None,
        updated_at=updated_at.isoformat() if updated_at is not None else None,
    )


def _is_svg_bytes(raw: bytes) -> bool:
    head = raw[:512].lstrip().lower()
    return head.startswith(b'<svg') or (head.startswith(b'<?xml') and b'<svg' in raw[:2048].lower())


def _process_logo_bytes(raw: bytes, filename: str, content_type: str) -> str:
    lower_name = (filename or '').strip().lower()
    lower_ct = (content_type or '').split(';', 1)[0].strip().lower()
    if lower_name.endswith('.svg') or lower_ct in ('image/svg+xml', 'text/xml', 'application/xml'):
        raise HTTPException(
            status_code=422,
            detail={'code': 'unsupported_logo_format', 'message': '禁止上传 SVG 文件，请使用 PNG、JPEG 或 WebP 格式图片'},
        )
    if len(raw) > MAX_LOGO_BYTES:
        raise HTTPException(
            status_code=413,
            detail={'code': 'logo_too_large', 'message': 'Logo 图片大小不能超过 512 KB'},
        )
    if not raw:
        raise HTTPException(
            status_code=422,
            detail={'code': 'unsupported_logo_format', 'message': '上传的 Logo 文件为空'},
        )
    if _is_svg_bytes(raw):
        raise HTTPException(
            status_code=422,
            detail={'code': 'unsupported_logo_format', 'message': '禁止上传 SVG 内容，请使用 PNG、JPEG 或 WebP 格式图片'},
        )
    if lower_ct and lower_ct not in _ALLOWED_LOGO_MIMES and lower_ct != 'application/octet-stream':
        raise HTTPException(
            status_code=422,
            detail={'code': 'unsupported_logo_format', 'message': 'Logo 仅支持 PNG、JPEG 或 WebP 格式图片'},
        )

    from PIL import Image, UnidentifiedImageError

    prev_max_pixels = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_LOGO_DIMENSION * MAX_LOGO_DIMENSION
    try:
        with Image.open(io.BytesIO(raw)) as img:
            fmt = (img.format or '').upper()
            if fmt not in _ALLOWED_LOGO_FORMATS:
                raise HTTPException(
                    status_code=422,
                    detail={'code': 'unsupported_logo_format', 'message': 'Logo 仅支持 PNG、JPEG 或 WebP 格式图片'},
                )
            width, height = img.size
            if width < 1 or height < 1 or width > MAX_LOGO_DIMENSION or height > MAX_LOGO_DIMENSION:
                raise HTTPException(
                    status_code=422,
                    detail={
                        'code': 'logo_dimensions_exceeded',
                        'message': f'Logo 图片分辨率不能超过 {MAX_LOGO_DIMENSION}×{MAX_LOGO_DIMENSION} 像素',
                    },
                )
            img.load()
            clean = img.convert('RGBA')
            clean.thumbnail(THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
            out_buf = io.BytesIO()
            clean.save(out_buf, format='PNG', optimize=True)
            png_bytes = out_buf.getvalue()
    except HTTPException:
        raise
    except Image.DecompressionBombError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                'code': 'logo_dimensions_exceeded',
                'message': f'Logo 图片像素超过安全上限（{MAX_LOGO_DIMENSION}×{MAX_LOGO_DIMENSION}）',
            },
        ) from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail={'code': 'unsupported_logo_format', 'message': '无法识别的图片文件，请上传合法的 PNG、JPEG 或 WebP'},
        ) from exc
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max_pixels

    return 'data:image/png;base64,' + base64.b64encode(png_bytes).decode('ascii')


def create_platform_router(session_factory) -> APIRouter:
    router = APIRouter(prefix='/api/platform', tags=['platform'])

    @router.get('/branding', response_model=PlatformBrandingOut)
    def get_branding():
        session = session_factory()
        try:
            row = get_or_none_platform_settings(session)
            return _build_branding_out(row)
        finally:
            session.close()

    @router.put('/branding', response_model=PlatformBrandingOut)
    def update_branding(
        body: PlatformBrandingUpdateIn,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        admin = auth_mod.require_admin(user_payload)
        title = (body.brand_title or '').strip()
        if not title or len(title) > 64:
            raise HTTPException(
                status_code=422,
                detail={'code': 'invalid_brand_title', 'message': '平台标题长度需为 1~64 个字符'},
            )
        subtitle = (body.brand_subtitle if body.brand_subtitle is not None else '').strip()
        if len(subtitle) > 128:
            raise HTTPException(
                status_code=422,
                detail={'code': 'invalid_brand_subtitle', 'message': '平台副标题长度不能超过 128 个字符'},
            )
        if body.brand_logo_preset is not None and body.brand_logo_preset not in _ALLOWED_LOGO_PRESETS:
            raise HTTPException(
                status_code=422,
                detail={'code': 'invalid_logo_preset', 'message': '不支持的 Logo 预设图标'},
            )
        if body.brand_theme is not None and body.brand_theme not in _ALLOWED_THEMES:
            raise HTTPException(
                status_code=422,
                detail={'code': 'invalid_theme', 'message': '不支持的界面主题'},
            )

        session = session_factory()
        try:
            row = _ensure_settings_row(session)
            row.brand_title = title
            if body.brand_subtitle is not None:
                row.brand_subtitle = subtitle
            if body.brand_theme is not None:
                row.brand_theme = body.brand_theme
            if body.clear_logo:
                row.brand_logo_data_url = None
                if body.brand_logo_preset in ('shield', 'compass', 'seal'):
                    row.brand_logo_preset = body.brand_logo_preset
                elif row.brand_logo_preset == 'custom':
                    row.brand_logo_preset = 'shield'
            elif body.brand_logo_preset is not None:
                if body.brand_logo_preset == 'custom' and not row.brand_logo_data_url:
                    raise HTTPException(
                        status_code=422,
                        detail={'code': 'custom_logo_missing', 'message': '尚未上传自定义 Logo，请先上传图片或选择预设图标'},
                    )
                row.brand_logo_preset = body.brand_logo_preset
            row.updated_by = str(admin.get('sub') or 'admin')
            row.updated_at = datetime.now()
            session.commit()
            session.refresh(row)
            out = _build_branding_out(row)
        except HTTPException:
            session.rollback()
            raise
        finally:
            session.close()

        auth_mod.record_audit(
            session_factory,
            user_name=str(admin.get('sub') or 'admin'),
            role=str(admin.get('role') or 'admin'),
            tenant_id=admin.get('tenant_id'),
            action='update_branding',
            target='/api/platform/branding',
            detail=f'title={out.brand_title}, theme={out.brand_theme}, preset={out.brand_logo_preset}',
            category='permission_change',
        )
        return out

    @router.post('/branding/logo', response_model=PlatformBrandingOut)
    async def upload_branding_logo(
        request: Request,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        admin = auth_mod.require_admin(user_payload)
        ct = (request.headers.get('content-type') or '').lower()
        if 'multipart/form-data' not in ct:
            raise HTTPException(
                status_code=422,
                detail={'code': 'multipart_required', 'message': '请使用 multipart/form-data 上传 Logo 图片'},
            )
        form = await request.form()
        upload = form.get('file')
        if upload is None or not hasattr(upload, 'read'):
            raise HTTPException(
                status_code=422,
                detail={'code': 'missing_logo_file', 'message': '缺少 Logo 文件字段 file'},
            )
        raw = await upload.read(MAX_LOGO_BYTES + 1)
        data_url = _process_logo_bytes(
            raw,
            filename=getattr(upload, 'filename', '') or '',
            content_type=getattr(upload, 'content_type', '') or '',
        )

        session = session_factory()
        try:
            row = _ensure_settings_row(session)
            row.brand_logo_data_url = data_url
            row.brand_logo_preset = 'custom'
            row.updated_by = str(admin.get('sub') or 'admin')
            row.updated_at = datetime.now()
            session.commit()
            session.refresh(row)
            out = _build_branding_out(row)
        except HTTPException:
            session.rollback()
            raise
        finally:
            session.close()

        auth_mod.record_audit(
            session_factory,
            user_name=str(admin.get('sub') or 'admin'),
            role=str(admin.get('role') or 'admin'),
            tenant_id=admin.get('tenant_id'),
            action='upload_branding_logo',
            target='/api/platform/branding/logo',
            detail=f'bytes={len(raw)}',
            category='permission_change',
        )
        return out

    @router.get('/security-policy', response_model=SecurityPolicyOut)
    def get_security_policy(
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        auth_mod.require_admin(user_payload)
        session = session_factory()
        try:
            row = get_or_none_platform_settings(session)
            return _build_security_policy_out(row)
        finally:
            session.close()

    @router.put('/security-policy', response_model=SecurityPolicyOut)
    def update_security_policy(
        body: SecurityPolicyUpdateIn,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        admin = auth_mod.require_admin(user_payload)
        if body.password_min_length < 8 or body.password_min_length > 32:
            raise HTTPException(
                status_code=422,
                detail={'code': 'invalid_password_min_length', 'message': '密码最小长度须在 8~32 位之间'},
            )

        session = session_factory()
        try:
            row = _ensure_settings_row(session)
            row.password_min_length = int(body.password_min_length)
            row.password_require_upper = bool(body.password_require_upper)
            row.password_require_lower = bool(body.password_require_lower)
            row.password_require_digit = bool(body.password_require_digit)
            row.password_require_special = bool(body.password_require_special)
            row.login_captcha_required = body.login_captcha_required
            row.login_agreement_required = body.login_agreement_required
            row.updated_by = str(admin.get('sub') or 'admin')
            row.updated_at = datetime.now()
            session.commit()
            session.refresh(row)
            out = _build_security_policy_out(row)
        except HTTPException:
            session.rollback()
            raise
        finally:
            session.close()

        auth_mod.record_audit(
            session_factory,
            user_name=str(admin.get('sub') or 'admin'),
            role=str(admin.get('role') or 'admin'),
            tenant_id=admin.get('tenant_id'),
            action='update_security_policy',
            target='/api/platform/security-policy',
            detail=(
                f'min_len={out.password_min_length}, upper={out.password_require_upper}, '
                f'lower={out.password_require_lower}, digit={out.password_require_digit}, '
                f'special={out.password_require_special}, captcha={out.login_captcha_required}, '
                f'agreement={out.login_agreement_required}'
            ),
            category='permission_change',
        )
        return out

    @router.get('/llm-usage/summary', response_model=LlmUsageSummaryOut)
    def get_llm_usage_summary(
        days: int = Query(default=30, ge=0, le=365),
        scope: Literal['all', 'tenant'] = Query(default='all'),
        tenant_id: Optional[int] = Query(default=None),
        module: Optional[str] = Query(default=None),
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        admin = auth_mod.require_admin(user_payload)
        session = session_factory()
        try:
            q, clean_mod = _build_usage_base_query(
                session,
                admin_tenant_id=admin.get('tenant_id'),
                days=days,
                scope=scope,
                tenant_id=tenant_id,
                module=module,
            )
            rows = q.order_by(LlmUsageLog.id.asc()).all()
            tenant_names: dict[int, str] = {
                int(t.id): str(t.name)
                for t in session.query(Tenant).all()
            }
            merged_pricing = get_merged_pricing_view(session)
        finally:
            session.close()

        pricing_catalog = get_effective_pricing_catalog()
        cat_currency = str(pricing_catalog.get('currency') or 'CNY').strip().upper() or 'CNY'
        cat_models: dict[str, dict[str, str]] = (
            pricing_catalog.get('models') if isinstance(pricing_catalog.get('models'), dict) else {}
        )
        cat_models_cf: dict[str, dict[str, str]] = {
            str(k).strip().lower(): v
            for k, v in cat_models.items()
            if isinstance(v, dict)
        }
        merged_by_cf: dict[str, dict[str, Any]] = merged_pricing.get('by_cf') or {}

        total_calls = 0
        total_prompt = 0
        total_completion = 0
        total_tokens = 0
        total_cost_dec = Decimal('0')
        priced_calls = 0
        unpriced_calls = 0
        estimated_token_calls = 0

        by_tenant_acc: dict[int, dict[str, Any]] = {}
        by_module_acc: dict[str, dict[str, Any]] = {}
        by_model_acc: dict[str, dict[str, Any]] = {}
        by_day_acc: dict[str, dict[str, Any]] = {}

        for r in rows:
            pt = max(0, int(r.prompt_tokens or 0))
            ct = max(0, int(r.completion_tokens or 0))
            tot = max(0, int(r.total_tokens if r.total_tokens is not None else (pt + ct)))
            is_priced = bool(r.pricing_matched) and r.estimated_cost is not None
            row_cost = Decimal(str(r.estimated_cost)) if is_priced else None
            is_est_tok = bool(r.usage_estimated)

            total_calls += 1
            total_prompt += pt
            total_completion += ct
            total_tokens += tot
            if is_priced and row_cost is not None:
                total_cost_dec += row_cost
                priced_calls += 1
            else:
                unpriced_calls += 1
            if is_est_tok:
                estimated_token_calls += 1

            tid = int(r.tenant_id)
            t_acc = by_tenant_acc.setdefault(
                tid,
                {
                    'tenant_id': tid,
                    'tenant_name': tenant_names.get(tid, f'租户 #{tid}'),
                    'calls': 0, 'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0,
                    'cost_dec': Decimal('0'), 'priced_calls': 0, 'unpriced_calls': 0,
                },
            )
            t_acc['calls'] += 1
            t_acc['prompt_tokens'] += pt
            t_acc['completion_tokens'] += ct
            t_acc['total_tokens'] += tot
            if is_priced and row_cost is not None:
                t_acc['cost_dec'] += row_cost
                t_acc['priced_calls'] += 1
            else:
                t_acc['unpriced_calls'] += 1

            mod_key = str(r.module or 'other').strip().lower() or 'other'
            m_acc = by_module_acc.setdefault(
                mod_key,
                {
                    'module': mod_key,
                    'module_label': USAGE_MODULE_LABELS.get(mod_key, mod_key),
                    'calls': 0, 'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0,
                    'cost_dec': Decimal('0'), 'priced_calls': 0, 'unpriced_calls': 0,
                },
            )
            m_acc['calls'] += 1
            m_acc['prompt_tokens'] += pt
            m_acc['completion_tokens'] += ct
            m_acc['total_tokens'] += tot
            if is_priced and row_cost is not None:
                m_acc['cost_dec'] += row_cost
                m_acc['priced_calls'] += 1
            else:
                m_acc['unpriced_calls'] += 1

            model_key = str(r.model_name or 'unknown').strip() or 'unknown'
            md_acc = by_model_acc.setdefault(
                model_key,
                {
                    'model_name': model_key,
                    'calls': 0, 'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0,
                    'cost_dec': Decimal('0'), 'priced_calls': 0, 'unpriced_calls': 0,
                    'currency': str(r.currency or cat_currency).strip().upper() or cat_currency,
                },
            )
            md_acc['calls'] += 1
            md_acc['prompt_tokens'] += pt
            md_acc['completion_tokens'] += ct
            md_acc['total_tokens'] += tot
            if is_priced and row_cost is not None:
                md_acc['cost_dec'] += row_cost
                md_acc['priced_calls'] += 1
            else:
                md_acc['unpriced_calls'] += 1

            day_key = r.created_at.strftime('%Y-%m-%d') if r.created_at else 'unknown'
            d_acc = by_day_acc.setdefault(
                day_key,
                {
                    'date': day_key,
                    'calls': 0, 'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0,
                    'cost_dec': Decimal('0'), 'priced_calls': 0, 'unpriced_calls': 0,
                },
            )
            d_acc['calls'] += 1
            d_acc['prompt_tokens'] += pt
            d_acc['completion_tokens'] += ct
            d_acc['total_tokens'] += tot
            if is_priced and row_cost is not None:
                d_acc['cost_dec'] += row_cost
                d_acc['priced_calls'] += 1
            else:
                d_acc['unpriced_calls'] += 1

        by_tenant_out = [
            LlmUsageTenantItemOut(
                tenant_id=a['tenant_id'],
                tenant_name=a['tenant_name'],
                calls=a['calls'],
                prompt_tokens=a['prompt_tokens'],
                completion_tokens=a['completion_tokens'],
                total_tokens=a['total_tokens'],
                estimated_cost=_fmt_usage_cost(a['cost_dec'], a['priced_calls'], '0.01'),
                estimated_cost_exact=_fmt_usage_cost(a['cost_dec'], a['priced_calls'], '0.0001'),
                unpriced_calls=a['unpriced_calls'],
            )
            for a in sorted(by_tenant_acc.values(), key=lambda x: (-x['total_tokens'], x['tenant_id']))
        ]

        by_module_out = [
            LlmUsageModuleItemOut(
                module=a['module'],
                module_label=a['module_label'],
                calls=a['calls'],
                prompt_tokens=a['prompt_tokens'],
                completion_tokens=a['completion_tokens'],
                total_tokens=a['total_tokens'],
                estimated_cost=_fmt_usage_cost(a['cost_dec'], a['priced_calls'], '0.01'),
                estimated_cost_exact=_fmt_usage_cost(a['cost_dec'], a['priced_calls'], '0.0001'),
                unpriced_calls=a['unpriced_calls'],
            )
            for a in sorted(by_module_acc.values(), key=lambda x: (-x['total_tokens'], x['module']))
        ]

        by_model_out: list[LlmUsageModelItemOut] = []
        for a in sorted(by_model_acc.values(), key=lambda x: (-x['total_tokens'], x['model_name'])):
            m_cf = a['model_name'].lower()
            cat_unit = cat_models.get(a['model_name']) or cat_models_cf.get(m_cf)
            m_entry = merged_by_cf.get(m_cf)
            if m_entry is not None:
                has_global_override = bool(m_entry.get('has_custom_override'))
                price_source = 'custom' if has_global_override else 'yaml_default'
                unit_in_m = m_entry.get('prompt_price_per_m')
                unit_out_m = m_entry.get('completion_price_per_m')
                if has_global_override:
                    unit_in_1k = format_decimal_plain(per_m_to_per_1k(unit_in_m))
                    unit_out_1k = format_decimal_plain(per_m_to_per_1k(unit_out_m))
                else:
                    unit_in_1k = (
                        str(cat_unit.get('prompt'))
                        if isinstance(cat_unit, dict) and cat_unit.get('prompt') is not None
                        else None
                    )
                    unit_out_1k = (
                        str(cat_unit.get('completion'))
                        if isinstance(cat_unit, dict) and cat_unit.get('completion') is not None
                        else None
                    )
                md_matched = True
            else:
                has_global_override = False
                price_source = 'personal_or_mixed' if a['priced_calls'] > 0 else 'unconfigured'
                unit_in_m = None
                unit_out_m = None
                unit_in_1k = None
                unit_out_1k = None
                md_matched = a['priced_calls'] > 0

            by_model_out.append(
                LlmUsageModelItemOut(
                    model_name=a['model_name'],
                    calls=a['calls'],
                    prompt_tokens=a['prompt_tokens'],
                    completion_tokens=a['completion_tokens'],
                    total_tokens=a['total_tokens'],
                    estimated_cost=_fmt_usage_cost(a['cost_dec'], a['priced_calls'], '0.01'),
                    estimated_cost_exact=_fmt_usage_cost(a['cost_dec'], a['priced_calls'], '0.0001'),
                    priced_calls=a['priced_calls'],
                    unpriced_calls=a['unpriced_calls'],
                    pricing_matched=md_matched,
                    unit_prompt_price=unit_in_1k,
                    unit_completion_price=unit_out_1k,
                    unit_prompt_price_per_m=unit_in_m,
                    unit_completion_price_per_m=unit_out_m,
                    price_source=price_source,
                    has_global_override=has_global_override,
                    currency=a['currency'],
                )
            )

        daily_out = [
            LlmUsageDailyItemOut(
                date=a['date'],
                calls=a['calls'],
                prompt_tokens=a['prompt_tokens'],
                completion_tokens=a['completion_tokens'],
                total_tokens=a['total_tokens'],
                estimated_cost=_fmt_usage_cost(a['cost_dec'], a['priced_calls'], '0.01'),
                estimated_cost_exact=_fmt_usage_cost(a['cost_dec'], a['priced_calls'], '0.0001'),
                unpriced_calls=a['unpriced_calls'],
            )
            for a in sorted(by_day_acc.values(), key=lambda x: x['date'])
        ]

        return LlmUsageSummaryOut(
            scope=scope,
            days=days,
            tenant_id=tenant_id,
            module_filter=clean_mod,
            total_calls=total_calls,
            prompt_tokens=total_prompt,
            completion_tokens=total_completion,
            total_tokens=total_tokens,
            estimated_cost=_fmt_usage_cost(total_cost_dec, priced_calls, '0.01'),
            estimated_cost_exact=_fmt_usage_cost(total_cost_dec, priced_calls, '0.0001'),
            currency=cat_currency,
            priced_calls=priced_calls,
            unpriced_calls=unpriced_calls,
            estimated_token_calls=estimated_token_calls,
            by_tenant=by_tenant_out,
            by_module=by_module_out,
            by_model=by_model_out,
            daily_trend=daily_out,
            pricing_catalog=pricing_catalog,
            pricing_disclaimer=USAGE_PRICING_DISCLAIMER,
        )

    @router.get('/llm-usage/logs', response_model=LlmUsageLogListOut)
    def list_llm_usage_logs(
        days: int = Query(default=30, ge=0, le=365),
        scope: Literal['all', 'tenant'] = Query(default='all'),
        tenant_id: Optional[int] = Query(default=None),
        module: Optional[str] = Query(default=None),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=20, ge=1, le=100),
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        admin = auth_mod.require_admin(user_payload)
        session = session_factory()
        try:
            q, _ = _build_usage_base_query(
                session,
                admin_tenant_id=admin.get('tenant_id'),
                days=days,
                scope=scope,
                tenant_id=tenant_id,
                module=module,
            )
            total = int(q.count())
            offset = (page - 1) * page_size
            rows = q.order_by(LlmUsageLog.id.desc()).offset(offset).limit(page_size).all()
            tenant_names: dict[int, str] = {
                int(t.id): str(t.name)
                for t in session.query(Tenant).all()
            }
        finally:
            session.close()

        items: list[LlmUsageLogItemOut] = []
        for r in rows:
            tid = int(r.tenant_id)
            mod_key = str(r.module or 'other').strip().lower() or 'other'
            est_cost = (
                format(Decimal(str(r.estimated_cost)).quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP), 'f')
                if (r.pricing_matched and r.estimated_cost is not None)
                else None
            )
            items.append(
                LlmUsageLogItemOut(
                    id=int(r.id),
                    tenant_id=tid,
                    tenant_name=tenant_names.get(tid, f'租户 #{tid}'),
                    user_id=int(r.user_id) if r.user_id is not None else None,
                    module=mod_key,
                    module_label=USAGE_MODULE_LABELS.get(mod_key, mod_key),
                    target_id=r.target_id,
                    call_type=str(r.call_type or 'chat'),
                    model_name=str(r.model_name or 'unknown'),
                    prompt_tokens=max(0, int(r.prompt_tokens or 0)),
                    completion_tokens=max(0, int(r.completion_tokens or 0)),
                    total_tokens=max(0, int(r.total_tokens or 0)),
                    estimated_cost=est_cost,
                    currency=str(r.currency or 'CNY'),
                    pricing_matched=bool(r.pricing_matched),
                    usage_estimated=bool(r.usage_estimated),
                    created_at=r.created_at.isoformat() if r.created_at else None,
                )
            )
        return LlmUsageLogListOut(total=total, page=page, page_size=page_size, items=items)

    @router.get('/llm-usage/export')
    def export_llm_usage_logs_csv(
        days: int = Query(default=30, ge=0, le=365),
        scope: Literal['all', 'tenant'] = Query(default='all'),
        tenant_id: Optional[int] = Query(default=None),
        module: Optional[str] = Query(default=None),
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        admin = auth_mod.require_admin(user_payload)
        session = session_factory()
        try:
            q, clean_mod = _build_usage_base_query(
                session,
                admin_tenant_id=admin.get('tenant_id'),
                days=days,
                scope=scope,
                tenant_id=tenant_id,
                module=module,
            )
            rows = q.order_by(LlmUsageLog.id.desc()).limit(_MAX_USAGE_EXPORT_ROWS).all()
            tenant_names: dict[int, str] = {
                int(t.id): str(t.name)
                for t in session.query(Tenant).all()
            }
        finally:
            session.close()

        buf = io.StringIO()
        buf.write('\ufeff')
        writer = csv.writer(buf, lineterminator='\n')
        writer.writerow([
            'ID', '租户', '功能模块', '业务对象', '调用类型', '模型名称',
            '输入Tokens', '输出Tokens', '总Tokens', '参考估算成本', '币种',
            '已配单价', 'Token估算', '记录时间(UTC)',
        ])
        for r in rows:
            tid = int(r.tenant_id)
            t_name = tenant_names.get(tid, f'租户 #{tid}')
            mod_label = USAGE_MODULE_LABELS.get(str(r.module or ''), str(r.module or ''))
            cost_str = (
                format(Decimal(str(r.estimated_cost)).quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP), 'f')
                if (r.pricing_matched and r.estimated_cost is not None)
                else ''
            )
            created_str = r.created_at.strftime('%Y-%m-%d %H:%M:%S') if r.created_at else ''
            writer.writerow([
                r.id,
                _sanitize_csv_cell(t_name),
                _sanitize_csv_cell(mod_label),
                _sanitize_csv_cell(r.target_id or ''),
                _sanitize_csv_cell(r.call_type or ''),
                _sanitize_csv_cell(r.model_name or ''),
                int(r.prompt_tokens or 0),
                int(r.completion_tokens or 0),
                int(r.total_tokens or 0),
                _sanitize_csv_cell(cost_str),
                _sanitize_csv_cell(r.currency or 'CNY'),
                '是' if r.pricing_matched else '否',
                '是' if r.usage_estimated else '否',
                _sanitize_csv_cell(created_str),
            ])

        auth_mod.record_audit(
            session_factory,
            user_name=str(admin.get('sub') or 'admin'),
            role=str(admin.get('role') or 'admin'),
            tenant_id=admin.get('tenant_id'),
            action='export_llm_usage',
            target='llm_usage_logs.csv',
            detail=f'scope={scope}, days={days}, tenant_id={tenant_id}, module={clean_mod}, count={len(rows)}',
            category='other_feature',
        )

        date_tag = datetime.now(timezone.utc).strftime('%Y%m%d')
        csv_bytes = buf.getvalue().encode('utf-8')
        return StreamingResponse(
            io.BytesIO(csv_bytes),
            media_type='text/csv; charset=utf-8',
            headers={'Content-Disposition': f'attachment; filename="llm_usage_logs_{date_tag}.csv"'},
        )

    @router.get('/llm-usage/pricing', response_model=ModelPricingListOut)
    def list_llm_model_pricing(
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        auth_mod.require_admin(user_payload)
        session = session_factory()
        try:
            merged = get_merged_pricing_view(session)
            return ModelPricingListOut(
                currency=merged['currency'],
                unit=merged['unit'],
                items=[ModelPricingItemOut(**it) for it in merged['items']],
            )
        finally:
            session.close()

    @router.put('/llm-usage/pricing', response_model=ModelPricingUpsertOut)
    def upsert_llm_model_pricing(
        body: ModelPricingUpsertIn,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        admin = auth_mod.require_admin(user_payload)
        actor_name = str(admin.get('sub') or 'admin')
        session = session_factory()
        try:
            res = upsert_global_model_pricing(
                session,
                model_name=body.model_name,
                prompt_price_per_m=body.prompt_price_per_m,
                completion_price_per_m=body.completion_price_per_m,
                currency=body.currency,
                backfill_unpriced=bool(body.backfill_unpriced),
                updated_by=actor_name,
            )
            session.commit()
        except ValueError as exc:
            session.rollback()
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except HTTPException:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise HTTPException(status_code=500, detail='保存全局模型单价失败') from exc
        finally:
            session.close()

        item_dict = res['item']
        auth_mod.record_audit(
            session_factory,
            user_name=actor_name,
            role=str(admin.get('role') or 'admin'),
            tenant_id=admin.get('tenant_id'),
            action='llm_pricing_upsert',
            target=f"model_pricing:{item_dict['model_name']}",
            detail=json.dumps(
                {
                    'model_name': item_dict['model_name'],
                    'prompt_price_per_m': item_dict['prompt_price_per_m'],
                    'completion_price_per_m': item_dict['completion_price_per_m'],
                    'currency': item_dict['currency'],
                    'backfill_unpriced': bool(body.backfill_unpriced),
                    'backfilled_count': int(res['backfilled_count']),
                },
                ensure_ascii=False,
            ),
            category='permission_change',
        )
        return ModelPricingUpsertOut(
            item=ModelPricingItemOut(**item_dict),
            backfilled_count=int(res['backfilled_count']),
        )

    @router.delete('/llm-usage/pricing/{model_name:path}', response_model=ModelPricingDeleteOut)
    def remove_llm_model_pricing(
        model_name: str,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        admin = auth_mod.require_admin(user_payload)
        actor_name = str(admin.get('sub') or 'admin')
        session = session_factory()
        try:
            res = delete_global_model_pricing(session, model_name=model_name)
            session.commit()
        except LookupError as exc:
            session.rollback()
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except HTTPException:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise HTTPException(status_code=500, detail='删除全局模型单价失败') from exc
        finally:
            session.close()

        auth_mod.record_audit(
            session_factory,
            user_name=actor_name,
            role=str(admin.get('role') or 'admin'),
            tenant_id=admin.get('tenant_id'),
            action='llm_pricing_delete',
            target=f"model_pricing:{res['model_name']}",
            detail=json.dumps(res, ensure_ascii=False),
            category='permission_change',
        )
        return ModelPricingDeleteOut(**res)

    return router
