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
from datetime import datetime
import io
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request

from backend import auth as auth_mod
from backend.models import PlatformSetting
from backend.schemas import (
    PlatformBrandingOut,
    PlatformBrandingUpdateIn,
    SecurityPolicyOut,
    SecurityPolicyUpdateIn,
)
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

    return router
