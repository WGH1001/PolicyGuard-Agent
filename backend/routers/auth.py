# -*- coding: utf-8 -*-
"""T23 / T29 / T42 / T50 · 登录、身份探测、密码设置/修改与公司智能体平台 SSO 路由：
- POST /api/auth/login    （bcrypt 密码校验；SSO 建号用户未设密码时引导走 SSO 或管理员重置）
- GET  /api/auth/me       （Bearer 身份探测）
- POST /api/auth/password （需登录态，设置或修改当前用户密码，已有哈希时强制校验 old_password）
- POST /api/auth/sso      （T50 公司智能体平台卡片跳转免密登录：SSO_SECRET 守卫 + HMAC-SHA256 验签 + 幂等建号）
"""
from datetime import datetime
import hashlib
import hmac
import os
import re
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func

from backend import auth as auth_mod
from backend import throttle as throttle_mod
from backend.models import PlatformSetting, Tenant, User
from backend.services.dictionaries import (
    load_dictionary_label_map,
    validate_user_group_codes,
)
from backend.services.enterprise import EnterpriseServiceError
from backend.services.notifications import create_notification_bg
from core.platform_security import (
    check_and_record_captcha_rate,
    extract_client_ip,
    get_agreement_payload,
    issue_captcha,
    normalize_password_policy,
    resolve_effective_security_flags,
    validate_password_against_policy,
    verify_captcha,
)
from backend.schemas import (
    AdminUserCreateRequest,
    AdminUserOut,
    AdminUserResetPasswordRequest,
    AdminUserUpdateRequest,
    AuditLogOut,  # noqa: F401  (审计契约同包导出)
    TenantCreateRequest,
    TenantOptionOut,
    TenantOut,
    TenantUpdateRequest,
)


# 三角色：admin 系统管理员 / reviewer 审核用户 / reader 普通用户。
_VALID_ROLES = ('admin', 'reviewer', 'reader')
_USERNAME_RE = re.compile(r'^[A-Za-z0-9_.\-]{1,64}$')
_TENANT_CODE_RE = re.compile(r'^[A-Za-z0-9_\-]{1,64}$')


def _validate_username(raw_username: str) -> str:
    cleaned = (raw_username or '').strip()
    if not _USERNAME_RE.match(cleaned):
        raise HTTPException(
            status_code=422,
            detail='用户名仅允许 1~64 位字母、数字、下划线、点或短横线',
        )
    return cleaned


def _load_security_settings(session_factory) -> tuple[dict, bool, bool]:
    session = session_factory()
    try:
        row = session.query(PlatformSetting).filter_by(id=1).first()
        policy = normalize_password_policy(row)
        cap_req, agr_req = resolve_effective_security_flags(row)
        return policy, cap_req, agr_req
    except Exception:
        return normalize_password_policy(None), *resolve_effective_security_flags(None)
    finally:
        session.close()


def _validate_password(raw_password: str, policy: Optional[dict] = None) -> str:
    ok, cleaned, err_msg = validate_password_against_policy(raw_password, policy)
    if not ok:
        raise HTTPException(
            status_code=422,
            detail={'code': 'password_policy_violation', 'message': err_msg},
        )
    return cleaned


def _validate_role(raw_role: str) -> str:
    if raw_role not in _VALID_ROLES:
        raise HTTPException(
            status_code=422,
            detail=f"角色仅支持 {_VALID_ROLES}",
        )
    return raw_role


def _tenant_to_out(t: Tenant, user_count: int = 0) -> TenantOut:
    return TenantOut(
        id=t.id,
        code=t.code,
        name=t.name,
        is_active=bool(getattr(t, 'is_active', True)),
        user_count=int(user_count),
        created_at=t.created_at.isoformat() if getattr(t, 'created_at', None) else None,
        updated_at=t.updated_at.isoformat() if getattr(t, 'updated_at', None) else None,
    )


def _user_to_admin_out(
    u: User,
    tenant_names: dict[int, str],
    dict_labels: Optional[dict[tuple[int, str, str], str]] = None,
) -> AdminUserOut:
    dept_code = getattr(u, 'department_code', None) or None
    pos_code = getattr(u, 'position_code', None) or None
    lbl_map = dict_labels or {}
    return AdminUserOut(
        id=u.id,
        username=u.username,
        display_name=u.display_name or u.username,
        role=u.role,
        tenant_id=u.tenant_id,
        tenant_name=tenant_names.get(u.tenant_id, ''),
        department_code=dept_code,
        department_label=(lbl_map.get((int(u.tenant_id), 'department', dept_code)) if dept_code else None),
        position_code=pos_code,
        position_label=(lbl_map.get((int(u.tenant_id), 'position', pos_code)) if pos_code else None),
        is_active=bool(getattr(u, 'is_active', True)),
        last_login_at=u.last_login_at.isoformat() if getattr(u, 'last_login_at', None) else None,
        created_at=u.created_at.isoformat() if getattr(u, 'created_at', None) else None,
    )


def compute_sso_signature(sso_secret: str, username: str, role: str, tenant_id: int, exp: int) -> str:
    """计算 T50 通用 SSO 签名：HMAC-SHA256(key=SSO_SECRET, msg=f'{username}|{role}|{tenant_id}|{exp}') hex。"""
    msg = f"{username}|{role}|{tenant_id}|{exp}"
    return hmac.new(
        sso_secret.encode('utf-8'),
        msg.encode('utf-8'),
        hashlib.sha256,
    ).hexdigest()


def create_auth_router(session_factory) -> APIRouter:
    """构建登录与密码管理路由（依赖注入版）。"""
    router = APIRouter(prefix='/api/auth', tags=['auth'])

    @router.get('/captcha')
    def get_captcha(request: Request):
        """签发纯离线 SVG 一次性图形验证码（按 IP 限流 30 次/分钟）。"""
        client_host = request.client.host if request.client is not None else ''
        client_ip = extract_client_ip(request.headers, client_host)
        if not check_and_record_captcha_rate(client_ip):
            raise HTTPException(
                status_code=429,
                detail={'code': 'captcha_rate_limited', 'message': '验证码获取过于频繁，请稍后再试'},
            )
        return issue_captcha()

    @router.get('/agreement')
    def get_agreement():
        """返回用户服务协议与内网隐私保护条例全文。"""
        return get_agreement_payload()

    @router.post('/login')
    def login(body: dict):
        """登录（bcrypt 密码校验；SSO 建号用户未设密码时引导走 SSO/重置）：

        规格:
            1. body = {'username': str, 'password'?: str|None,
               'captcha_id'?: str, 'captcha_code'?: str, 'agreement_accepted'?: bool}；
            2. 当策略启用协议勾选或图形验证码时，先校验协议与验证码再查用户（避免信息泄漏）；
            3. users 表按 username 精确查询，不存在 404（"用户不存在，请检查用户名或联系管理员"）；
            4. password_hash 非空时必须携带非空 password 且通过 bcrypt 校验，
               否则 401（"用户名或密码错误"）；
            5. password_hash 为空的 SSO 建号用户不允许密码登录，返回 401 并提示通过 SSO 登录；
            6. auth_mod.create_token(username, role, tenant_id) 签发；
            7. 审计留痕：action='login', target=f'user:{username}'；
            8. 返回 {'token': str, 'must_change_password': bool,
               'user': {'username', 'display_name', 'role', 'tenant_id', 'must_change_password'}}。
        """
        if not isinstance(body, dict):
            raise HTTPException(status_code=422, detail='请求体必须为 JSON 对象')
        _, captcha_required, agreement_required = _load_security_settings(session_factory)
        if agreement_required and body.get('agreement_accepted') is not True:
            raise HTTPException(
                status_code=422,
                detail={
                    'code': 'agreement_required',
                    'message': '请先阅读并勾选同意《用户协议》与《隐私条例》',
                },
            )
        if captcha_required:
            if not verify_captcha(body.get('captcha_id'), body.get('captcha_code')):
                raise HTTPException(
                    status_code=422,
                    detail={
                        'code': 'captcha_invalid',
                        'message': '验证码错误或已过期，请刷新重试',
                    },
                )
        raw_username = body.get('username')
        if not isinstance(raw_username, str) or not raw_username.strip():
            raise HTTPException(status_code=422, detail='username 不能为空')
        username = raw_username.strip()
        raw_password = body.get('password')

        session = session_factory()
        try:
            user = session.query(User).filter_by(username=username).first()
            if user is None:
                raise HTTPException(
                    status_code=404,
                    detail='用户不存在，请检查用户名或联系管理员',
                )
            u_id = user.id
            u_name = user.username
            u_display = user.display_name
            u_role = user.role
            u_tenant_id = user.tenant_id
            u_pwd_hash = (user.password_hash or '').strip() if user.password_hash else ''
            u_active = bool(getattr(user, 'is_active', True))
            u_tv = int(getattr(user, 'token_version', 1) or 1)
            tenant = session.query(Tenant).filter_by(id=u_tenant_id).first()
            t_active = bool(getattr(tenant, 'is_active', True)) if tenant is not None else True
            t_name = tenant.name if tenant is not None else ''
        finally:
            session.close()

        # T53 登录防爆破：连续 5 次密码错误的账号锁定 5 分钟（校验前先检查）；
        # 用户不存在（上方 404）与格式错误（上方 422）均不计数。
        throttle_mod.check_locked(username)

        # bcrypt 密码校验；SSO 建号且尚未设密码的账号不允许密码登录
        if not u_pwd_hash:
            raise HTTPException(
                status_code=401,
                detail='该账号尚未设置密码，请通过公司智能体平台 SSO 登录，或联系管理员重置密码',
            )
        if not isinstance(raw_password, str) or not auth_mod.verify_password(raw_password, u_pwd_hash):
            throttle_mod.record_failure(username)
            raise HTTPException(status_code=401, detail='用户名或密码错误')
        must_change_password = False

        if not u_active:
            raise HTTPException(status_code=401, detail='该账号已被停用，请联系管理员')
        if not t_active:
            raise HTTPException(status_code=401, detail='所属租户已被停用，请联系管理员')

        throttle_mod.record_success(username)

        # 记录最近登录时间
        session_upd = session_factory()
        try:
            u_row = session_upd.query(User).filter_by(id=u_id).first()
            if u_row is not None:
                u_row.last_login_at = datetime.now()
                session_upd.commit()
        except Exception:
            session_upd.rollback()
        finally:
            session_upd.close()

        token = auth_mod.create_token(
            username=u_name,
            role=u_role,
            tenant_id=u_tenant_id,
            user_id=u_id,
            token_version=u_tv,
        )
        auth_mod.record_audit(
            session_factory,
            user_name=u_name,
            role=u_role,
            tenant_id=u_tenant_id,
            action='login',
            target=f'user:{u_name}',
        )
        return {
            'token': token,
            'must_change_password': must_change_password,
            'user': {
                'id': u_id,
                'username': u_name,
                'display_name': u_display,
                'role': u_role,
                'tenant_id': u_tenant_id,
                'tenant_name': t_name,
                'must_change_password': must_change_password,
            },
        }

    @router.post('/sso')
    def sso_login(body: dict):
        """T50 公司智能体平台 SSO 卡片跳转免密登录（通用 HMAC-SHA256 签名骨架）：

        规格:
            1. 架构侧硬约束 1：环境变量 SSO_SECRET 未配置（缺失或空白）时直接返回 503（防裸奔）；
            2. body = {'username': str, 'role': str, 'tenant_id': int, 'exp': int, 'sig': str}；
            3. exp 过期（< 当前 unix 时间戳）→ 401；
            4. sig != HMAC-SHA256(SSO_SECRET, f"{username}|{role}|{tenant_id}|{exp}").hexdigest() → 403；
            5. 架构侧硬约束 2（幂等建号）：username 已存在 → 直接匹配返回该用户；
               不存在 → 按平台参数自动创建 User（role/tenant_id 落库）；
            6. 调用 auth_mod.create_token 签发本系统 token，记录审计日志 action='sso_login'，
               返回 {'token', 'must_change_password', 'user'}（对齐 /api/auth/login 响应结构）。
        """
        sso_secret = os.environ.get('SSO_SECRET', '').strip()
        if not sso_secret:
            raise HTTPException(
                status_code=503,
                detail='SSO 单点登录未启用：服务端未配置环境变量 SSO_SECRET',
            )

        if not isinstance(body, dict):
            raise HTTPException(status_code=422, detail='请求体必须为 JSON 对象')

        raw_username = body.get('username')
        raw_role = body.get('role')
        raw_tenant_id = body.get('tenant_id')
        raw_exp = body.get('exp')
        raw_sig = body.get('sig')

        if not isinstance(raw_username, str) or not raw_username.strip():
            raise HTTPException(status_code=422, detail='username 不能为空')
        if not isinstance(raw_role, str) or raw_role.strip() not in _VALID_ROLES:
            raise HTTPException(
                status_code=422,
                detail="role 必须为 'admin'、'reviewer' 或 'reader'",
            )
        if raw_tenant_id is None or isinstance(raw_tenant_id, bool):
            raise HTTPException(status_code=422, detail='tenant_id 必须为整数')
        if raw_exp is None or isinstance(raw_exp, bool):
            raise HTTPException(status_code=422, detail='exp 必须为整数时间戳')
        if not isinstance(raw_sig, str) or not raw_sig.strip():
            raise HTTPException(status_code=422, detail='sig 签名不能为空')

        try:
            tenant_id = int(raw_tenant_id)
            exp = int(raw_exp)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail='tenant_id 与 exp 必须为有效整数') from exc

        username = raw_username.strip()
        role = raw_role.strip()
        sig = raw_sig.strip().lower()

        if exp < int(time.time()):
            raise HTTPException(status_code=401, detail='SSO 凭据已过期，请从公司智能体平台重新发起跳转')

        expected_sig = compute_sso_signature(sso_secret, username, role, tenant_id, exp).lower()
        if not hmac.compare_digest(expected_sig, sig):
            raise HTTPException(status_code=403, detail='SSO 签名校验失败，拒绝访问')

        raw_display = body.get('display_name')
        display_name = (
            raw_display.strip()
            if isinstance(raw_display, str) and raw_display.strip()
            else username
        )

        session = session_factory()
        try:
            user = session.query(User).filter_by(username=username).first()
            if user is None:
                tenant_obj = session.query(Tenant).filter_by(id=tenant_id).first()
                if tenant_obj is None:
                    tenant_obj = (
                        session.query(Tenant)
                        .filter(Tenant.is_active.is_(True))
                        .order_by(Tenant.id.asc())
                        .first()
                    )
                if tenant_obj is None:
                    tenant_obj = Tenant(
                        id=tenant_id,
                        code=f'tenant_sso_{tenant_id}',
                        name=f'租户#{tenant_id}',
                        is_active=True,
                    )
                    session.add(tenant_obj)
                    session.flush()
                elif not bool(getattr(tenant_obj, 'is_active', True)):
                    raise HTTPException(status_code=401, detail='目标租户已被停用，无法完成 SSO 登录')

                user = User(
                    username=username,
                    display_name=display_name,
                    role=role,
                    tenant_id=tenant_obj.id,
                    is_active=True,
                    token_version=1,
                    last_login_at=datetime.now(),
                )
                session.add(user)
                session.commit()
                session.refresh(user)
                t_name = tenant_obj.name
            else:
                if not bool(getattr(user, 'is_active', True)):
                    raise HTTPException(status_code=401, detail='该账号已被停用，无法完成 SSO 登录')
                tenant_obj = session.query(Tenant).filter_by(id=user.tenant_id).first()
                if tenant_obj is not None and not bool(getattr(tenant_obj, 'is_active', True)):
                    raise HTTPException(status_code=401, detail='所属租户已被停用，无法完成 SSO 登录')
                user.last_login_at = datetime.now()
                session.commit()
                session.refresh(user)
                t_name = tenant_obj.name if tenant_obj is not None else ''

            u_id = user.id
            u_name = user.username
            u_display = user.display_name
            u_role = user.role
            u_tenant_id = user.tenant_id
            u_tv = int(getattr(user, 'token_version', 1) or 1)
        except HTTPException:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise HTTPException(status_code=500, detail=f'SSO 登录建号失败：{exc}') from exc
        finally:
            session.close()

        token = auth_mod.create_token(
            username=u_name,
            role=u_role,
            tenant_id=u_tenant_id,
            user_id=u_id,
            token_version=u_tv,
        )
        auth_mod.record_audit(
            session_factory,
            user_name=u_name,
            role=u_role,
            tenant_id=u_tenant_id,
            action='sso_login',
            target=f'user:{u_name}',
        )
        return {
            'token': token,
            'must_change_password': False,
            'user': {
                'id': u_id,
                'username': u_name,
                'display_name': u_display,
                'role': u_role,
                'tenant_id': u_tenant_id,
                'tenant_name': t_name,
                'must_change_password': False,
            },
        }

    @router.get('/me')
    def me(user_payload: Optional[dict] = Depends(auth_mod.get_optional_user)):
        """返回当前身份：payload 有效 → {'id', 'username', 'display_name', 'role', 'tenant_id', 'tenant_name'}；
        无/坏 token → 401（本端点是身份探测点，宽松模式也必须明确 401 而非匿名）。"""
        if user_payload is None:
            raise HTTPException(
                status_code=401,
                detail='未登录或身份凭据无效，请提供有效的 Authorization: Bearer <token>',
            )
        uname = user_payload.get('sub')
        tid = user_payload.get('tenant_id')
        display_name = user_payload.get('display_name') or uname
        tenant_name = user_payload.get('tenant_name') or ''
        uid = user_payload.get('uid')

        if uid is None or not tenant_name:
            session = session_factory()
            try:
                u_row = session.query(User).filter_by(username=uname).first()
                if u_row is not None:
                    uid = u_row.id
                    display_name = u_row.display_name or u_row.username
                    tid = u_row.tenant_id
                if tid is not None:
                    t_row = session.query(Tenant).filter_by(id=int(tid)).first()
                    if t_row is not None:
                        tenant_name = t_row.name
            finally:
                session.close()

        return {
            'id': uid,
            'username': uname,
            'display_name': display_name,
            'role': user_payload.get('role'),
            'tenant_id': tid,
            'tenant_name': tenant_name,
        }

    @router.post('/password')
    def set_or_change_password(
        body: dict,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        """设置或修改当前登录用户的密码（T42 / T79）：

        修改成功后自增 token_version 令其他设备旧会话失效，并签发返回新 token 供当前前端无缝刷新。
        """
        if user_payload is None:
            raise HTTPException(
                status_code=401,
                detail='未登录或身份凭据无效，请提供有效的 Authorization: Bearer <token>',
            )
        if not isinstance(body, dict):
            raise HTTPException(status_code=422, detail='请求体必须为 JSON 对象')

        raw_new = body.get('new_password')
        if not isinstance(raw_new, str) or not raw_new.strip():
            raise HTTPException(
                status_code=422,
                detail={'code': 'password_policy_violation', 'message': 'new_password 不能为空'},
            )
        policy, _, _ = _load_security_settings(session_factory)
        new_password = _validate_password(raw_new, policy)

        raw_old = body.get('old_password')
        username = str(user_payload.get('sub') or '').strip()

        session = session_factory()
        try:
            user = session.query(User).filter_by(username=username).first()
            if user is None:
                raise HTTPException(status_code=404, detail=f'未找到当前登录用户：{username}')

            existing_hash = (user.password_hash or '').strip() if user.password_hash else ''
            if existing_hash:
                if not isinstance(raw_old, str) or not auth_mod.verify_password(raw_old, existing_hash):
                    raise HTTPException(status_code=401, detail='原密码错误')

            user.password_hash = auth_mod.hash_password(new_password)
            user.token_version = int(getattr(user, 'token_version', 1) or 1) + 1
            u_id = user.id
            u_name = user.username
            u_role = user.role
            u_tenant_id = user.tenant_id
            u_tv = int(user.token_version)
            session.commit()
        except HTTPException:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise HTTPException(status_code=500, detail=f'修改密码失败：{exc}') from exc
        finally:
            session.close()

        new_token = auth_mod.create_token(
            username=u_name,
            role=u_role,
            tenant_id=u_tenant_id,
            user_id=u_id,
            token_version=u_tv,
        )
        auth_mod.record_audit(
            session_factory,
            user_name=u_name,
            role=u_role,
            tenant_id=u_tenant_id,
            action='change_password',
            target=f'user:{u_name}',
        )
        create_notification_bg(
            session_factory,
            tenant_id=int(u_tenant_id),
            recipient_user_id=int(u_id),
            category='permission',
            title='登录密码已修改',
            content='您的账号登录密码已成功更新，如非本人操作请立即联系系统管理员处理。',
            related_type='security',
            link_path='/change-password',
        )
        return {
            'status': 'ok',
            'username': u_name,
            'must_change_password': False,
            'token': new_token,
        }

    # ── T79 部门/业务线管理与员工账号管理端点 ──────────────────────────────

    @router.get('/tenants/options', response_model=list[TenantOptionOut])
    def list_tenant_options(
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        """[登录用户] 获取所有活跃部门精简选项（供前端全站下拉与部门名映射使用）。"""
        auth_mod.require_user(user_payload)
        session = session_factory()
        try:
            tenants = (
                session.query(Tenant)
                .filter(Tenant.is_active.is_(True))
                .order_by(Tenant.id.asc())
                .all()
            )
            return [
                TenantOptionOut(id=t.id, code=t.code, name=t.name, label=t.name)
                for t in tenants
            ]
        finally:
            session.close()

    @router.get('/tenants', response_model=list[TenantOut])
    def list_tenants(
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        """[Admin] 列出全部业务部门（含停用部门与关联用户数）。"""
        auth_mod.require_admin(user_payload)
        session = session_factory()
        try:
            tenants = session.query(Tenant).order_by(Tenant.id.asc()).all()
            counts_rows = (
                session.query(User.tenant_id, func.count(User.id))
                .group_by(User.tenant_id)
                .all()
            )
            user_counts = {int(tid): int(cnt) for tid, cnt in counts_rows if tid is not None}
            return [_tenant_to_out(t, user_counts.get(t.id, 0)) for t in tenants]
        finally:
            session.close()

    @router.post('/tenants', response_model=TenantOut)
    def create_tenant(
        body: TenantCreateRequest,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        """[Admin] 新建租户/部门。"""
        admin = auth_mod.require_admin(user_payload)
        name = (body.name or '').strip()
        if not name:
            raise HTTPException(status_code=422, detail='部门名称不能为空')

        raw_code = (body.code or '').strip() if body.code is not None else ''
        if raw_code and not _TENANT_CODE_RE.match(raw_code):
            raise HTTPException(
                status_code=422,
                detail='部门编码仅允许 1~64 位字母、数字、下划线或短横线',
            )

        session = session_factory()
        try:
            dup_name = session.query(Tenant).filter_by(name=name).first()
            if dup_name is not None:
                raise HTTPException(status_code=409, detail=f'部门「{name}」已存在')

            if raw_code:
                dup_code = session.query(Tenant).filter_by(code=raw_code).first()
                if dup_code is not None:
                    raise HTTPException(status_code=409, detail=f'部门编码「{raw_code}」已存在')
                eff_code = raw_code
            else:
                seq = session.query(Tenant).count() + 1
                while session.query(Tenant).filter_by(code=f'dept_custom_{seq}').first() is not None:
                    seq += 1
                eff_code = f'dept_custom_{seq}'

            tenant = Tenant(
                code=eff_code,
                name=name,
                is_active=True,
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )
            session.add(tenant)
            session.flush()
            session.commit()
            session.refresh(tenant)
            out = _tenant_to_out(tenant, 0)
        except HTTPException:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise HTTPException(status_code=500, detail=f'新建部门失败：{exc}') from exc
        finally:
            session.close()

        auth_mod.record_audit(
            session_factory,
            user_name=str(admin.get('sub') or 'admin'),
            role=str(admin.get('role') or 'admin'),
            tenant_id=admin.get('tenant_id'),
            action='admin_create_tenant',
            target=f'tenant:{out.id}',
            detail=f'name={out.name}, code={out.code}',
        )
        return out

    @router.patch('/tenants/{tenant_id}', response_model=TenantOut)
    def update_tenant(
        tenant_id: int,
        body: TenantUpdateRequest,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        """[Admin] 重命名或启用/停用业务部门（含防自锁与末位超管保护护栏）。"""
        admin = auth_mod.require_admin(user_payload)
        session = session_factory()
        try:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if tenant is None:
                raise HTTPException(status_code=404, detail='目标部门不存在')

            old_name = tenant.name
            was_active = bool(getattr(tenant, 'is_active', True))
            new_name = old_name
            if body.name is not None:
                new_name = body.name.strip()
                if not new_name:
                    raise HTTPException(status_code=422, detail='部门名称不能为空')
                dup = (
                    session.query(Tenant)
                    .filter(Tenant.name == new_name, Tenant.id != tenant_id)
                    .first()
                )
                if dup is not None:
                    raise HTTPException(status_code=409, detail=f'部门「{new_name}」已存在')

            new_active = was_active if body.is_active is None else bool(body.is_active)
            if was_active and not new_active:
                admin_tid = admin.get('tenant_id')
                if admin_tid is not None and int(admin_tid) == int(tenant_id):
                    raise HTTPException(
                        status_code=409,
                        detail='不能停用当前管理员自己所属的部门',
                    )
                other_active_admins = (
                    session.query(User)
                    .join(Tenant, User.tenant_id == Tenant.id)
                    .filter(
                        User.role == 'admin',
                        User.is_active.is_(True),
                        Tenant.is_active.is_(True),
                        Tenant.id != tenant_id,
                    )
                    .count()
                )
                if other_active_admins <= 0:
                    raise HTTPException(
                        status_code=409,
                        detail='系统至少需保留 1 名活跃管理员，无法停用该部门',
                    )

            tenant.name = new_name
            tenant.is_active = new_active
            tenant.updated_at = datetime.now()

            if was_active and not new_active:
                dept_users = session.query(User).filter_by(tenant_id=tenant_id).all()
                for du in dept_users:
                    du.token_version = int(getattr(du, 'token_version', 1) or 1) + 1

            user_cnt = session.query(User).filter_by(tenant_id=tenant_id).count()
            session.commit()
            session.refresh(tenant)
            out = _tenant_to_out(tenant, user_cnt)
        except HTTPException:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise HTTPException(status_code=500, detail=f'更新部门失败：{exc}') from exc
        finally:
            session.close()

        auth_mod.record_audit(
            session_factory,
            user_name=str(admin.get('sub') or 'admin'),
            role=str(admin.get('role') or 'admin'),
            tenant_id=admin.get('tenant_id'),
            action='admin_update_tenant',
            target=f'tenant:{tenant_id}',
            detail=f'name={out.name}, is_active={out.is_active}',
        )
        return out

    @router.get('/users', response_model=list[AdminUserOut])
    def list_users(
        tenant_id: Optional[int] = None,
        role: Optional[str] = None,
        department_code: Optional[str] = None,
        position_code: Optional[str] = None,
        include_inactive: bool = True,
        keyword: Optional[str] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        """[Admin] 查询平台员工账号列表（支持按部门/角色/分组字典/状态/关键字过滤）。"""
        auth_mod.require_admin(user_payload)
        session = session_factory()
        try:
            tenant_names = {t.id: t.name for t in session.query(Tenant).all()}
            dict_labels = load_dictionary_label_map(session, set(tenant_names.keys()))
            query = session.query(User)
            if tenant_id is not None:
                query = query.filter(User.tenant_id == tenant_id)
            if role is not None and role.strip():
                query = query.filter(User.role == role.strip())
            if department_code is not None and department_code.strip():
                query = query.filter(User.department_code == department_code.strip())
            if position_code is not None and position_code.strip():
                query = query.filter(User.position_code == position_code.strip())
            if not include_inactive:
                query = query.filter(User.is_active.is_(True))
            users = query.order_by(User.id.asc()).all()
            kw = (keyword or '').strip().lower()
            out_list = []
            for u in users:
                tname = tenant_names.get(u.tenant_id, '')
                if kw:
                    hay = f"{u.username} {u.display_name or ''} {tname}".lower()
                    if kw not in hay:
                        continue
                out_list.append(_user_to_admin_out(u, tenant_names, dict_labels))
            return out_list
        finally:
            session.close()

    @router.post('/users', response_model=AdminUserOut)
    def create_user(
        body: AdminUserCreateRequest,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        """[Admin] 新建员工账号并归属指定部门与角色。"""
        admin = auth_mod.require_admin(user_payload)
        username = _validate_username(body.username)
        role = _validate_role(body.role)
        display_name = (body.display_name or '').strip() or username
        policy, _, _ = _load_security_settings(session_factory)

        session = session_factory()
        try:
            tenant = session.query(Tenant).filter_by(id=body.tenant_id).first()
            if tenant is None:
                raise HTTPException(status_code=404, detail='目标所属部门不存在')
            if not bool(getattr(tenant, 'is_active', True)):
                raise HTTPException(status_code=409, detail='目标所属部门已停用，无法归入新账号')

            existing = session.query(User).filter_by(username=username).first()
            if existing is not None:
                raise HTTPException(status_code=409, detail=f'用户名「{username}」已存在')

            password = _validate_password(body.password, policy)
            try:
                dept_code, pos_code = validate_user_group_codes(
                    session,
                    int(tenant.id),
                    department_code=body.department_code,
                    position_code=body.position_code,
                )
            except EnterpriseServiceError as exc:
                raise HTTPException(
                    status_code=exc.status_code,
                    detail={'code': exc.code, 'message': exc.message},
                ) from exc

            now = datetime.now()
            user = User(
                username=username,
                display_name=display_name,
                role=role,
                tenant_id=tenant.id,
                department_code=dept_code,
                position_code=pos_code,
                password_hash=auth_mod.hash_password(password),
                is_active=True,
                token_version=1,
                created_at=now,
                updated_at=now,
            )
            session.add(user)
            session.commit()
            session.refresh(user)
            dict_labels = load_dictionary_label_map(session, {int(tenant.id)})
            out = _user_to_admin_out(user, {tenant.id: tenant.name}, dict_labels)
        except HTTPException:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise HTTPException(status_code=500, detail=f'新建账号失败：{exc}') from exc
        finally:
            session.close()

        auth_mod.record_audit(
            session_factory,
            user_name=str(admin.get('sub') or 'admin'),
            role=str(admin.get('role') or 'admin'),
            tenant_id=admin.get('tenant_id'),
            action='admin_create_user',
            target=f'user:{out.username}',
            detail=f'role={out.role}, tenant_id={out.tenant_id}',
        )
        return out

    @router.patch('/users/{user_id}', response_model=AdminUserOut)
    def update_user(
        user_id: int,
        body: AdminUserUpdateRequest,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        """[Admin] 修改员工姓名、所属部门、角色或启停状态（含双护栏与 token_version 失效）。"""
        admin = auth_mod.require_admin(user_payload)
        session = session_factory()
        try:
            target_user = session.query(User).filter_by(id=user_id).first()
            if target_user is None:
                raise HTTPException(status_code=404, detail='目标用户不存在')

            old_role = target_user.role
            old_active = bool(getattr(target_user, 'is_active', True))
            old_tenant_id = target_user.tenant_id

            new_role = old_role if body.role is None else _validate_role(body.role)
            new_active = old_active if body.is_active is None else bool(body.is_active)
            new_tenant_id = old_tenant_id

            if body.tenant_id is not None and int(body.tenant_id) != int(old_tenant_id):
                target_tenant = session.query(Tenant).filter_by(id=int(body.tenant_id)).first()
                if target_tenant is None:
                    raise HTTPException(status_code=404, detail='目标所属部门不存在')
                if not bool(getattr(target_tenant, 'is_active', True)):
                    raise HTTPException(status_code=409, detail='目标所属部门已停用，无法调入账号')
                new_tenant_id = target_tenant.id

            # 护栏 1：系统至少保留 1 名活跃超级管理员（且所属部门须处于启用状态）
            old_tenant = session.query(Tenant).filter_by(id=old_tenant_id).first()
            old_tenant_active = bool(getattr(old_tenant, 'is_active', True)) if old_tenant is not None else False
            was_active_admin = old_role == 'admin' and old_active and old_tenant_active
            will_lose_active_admin = (not new_active) or (new_role != 'admin')
            if was_active_admin and will_lose_active_admin:
                active_admin_count = (
                    session.query(User)
                    .join(Tenant, User.tenant_id == Tenant.id)
                    .filter(
                        User.role == 'admin',
                        User.is_active.is_(True),
                        Tenant.is_active.is_(True),
                    )
                    .count()
                )
                if active_admin_count <= 1:
                    raise HTTPException(
                        status_code=409,
                        detail='系统至少需保留 1 名活跃管理员，无法禁用或降级最后一名管理员',
                    )

            # 护栏 2：禁止管理员禁用或降级自己
            admin_uname = str(admin.get('sub') or '').strip()
            if admin_uname and target_user.username == admin_uname and (
                not new_active or new_role != old_role
            ):
                raise HTTPException(
                    status_code=409,
                    detail='不能禁用自己或降级/更改自己的管理员角色',
                )

            dept_in_set = 'department_code' in body.model_fields_set
            pos_in_set = 'position_code' in body.model_fields_set
            if dept_in_set or pos_in_set or (new_tenant_id != old_tenant_id):
                cand_dept = body.department_code if dept_in_set else (
                    None if new_tenant_id != old_tenant_id else getattr(target_user, 'department_code', None)
                )
                cand_pos = body.position_code if pos_in_set else (
                    None if new_tenant_id != old_tenant_id else getattr(target_user, 'position_code', None)
                )
                try:
                    new_dept_code, new_pos_code = validate_user_group_codes(
                        session,
                        int(new_tenant_id),
                        department_code=cand_dept,
                        position_code=cand_pos,
                    )
                except EnterpriseServiceError as exc:
                    raise HTTPException(
                        status_code=exc.status_code,
                        detail={'code': exc.code, 'message': exc.message},
                    ) from exc
                target_user.department_code = new_dept_code
                target_user.position_code = new_pos_code

            if body.display_name is not None:
                cleaned = body.display_name.strip()
                target_user.display_name = cleaned or target_user.username
            target_user.role = new_role
            target_user.tenant_id = new_tenant_id
            target_user.is_active = new_active
            target_user.updated_at = datetime.now()

            perm_changed = (new_active != old_active) or (new_role != old_role) or (new_tenant_id != old_tenant_id)
            if perm_changed:
                target_user.token_version = int(getattr(target_user, 'token_version', 1) or 1) + 1

            session.commit()
            session.refresh(target_user)
            tenant_names = {t.id: t.name for t in session.query(Tenant).all()}
            dict_labels = load_dictionary_label_map(session, set(tenant_names.keys()))
            out = _user_to_admin_out(target_user, tenant_names, dict_labels)
        except HTTPException:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise HTTPException(status_code=500, detail=f'更新账号失败：{exc}') from exc
        finally:
            session.close()

        auth_mod.record_audit(
            session_factory,
            user_name=str(admin.get('sub') or 'admin'),
            role=str(admin.get('role') or 'admin'),
            tenant_id=admin.get('tenant_id'),
            action='admin_update_user',
            target=f'user:{out.username}',
            detail=f'role={out.role}, tenant_id={out.tenant_id}, is_active={out.is_active}',
        )
        if perm_changed:
            change_parts = []
            if new_role != old_role:
                change_parts.append(f'角色变更为 {new_role}')
            if new_tenant_id != old_tenant_id:
                change_parts.append('所属租户已调整')
            if new_active != old_active:
                change_parts.append('账号已启用' if new_active else '账号已停用')
            create_notification_bg(
                session_factory,
                tenant_id=int(out.tenant_id),
                recipient_user_id=int(out.id),
                category='permission',
                title='账号权限或状态已变更',
                content=f'系统管理员已更新您的账号：{"；".join(change_parts)}。如非预期请及时联系管理员。',
                related_type='user',
                link_path='/overview',
            )
        return out

    @router.post('/users/{user_id}/reset-password')
    def reset_user_password(
        user_id: int,
        body: AdminUserResetPasswordRequest,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        """[Admin] 管理员为指定账号重置登录密码（审计绝不记录明文或哈希）。"""
        admin = auth_mod.require_admin(user_payload)
        policy, _, _ = _load_security_settings(session_factory)
        new_pw = _validate_password(body.new_password, policy)

        session = session_factory()
        try:
            target_user = session.query(User).filter_by(id=user_id).first()
            if target_user is None:
                raise HTTPException(status_code=404, detail='目标用户不存在')
            target_user.password_hash = auth_mod.hash_password(new_pw)
            target_user.token_version = int(getattr(target_user, 'token_version', 1) or 1) + 1
            target_user.updated_at = datetime.now()
            target_uname = target_user.username
            target_uid = int(target_user.id)
            target_tid = int(target_user.tenant_id)
            session.commit()
        except HTTPException:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise HTTPException(status_code=500, detail=f'重置密码失败：{exc}') from exc
        finally:
            session.close()

        throttle_mod.reset_login_throttle(target_uname)
        auth_mod.record_audit(
            session_factory,
            user_name=str(admin.get('sub') or 'admin'),
            role=str(admin.get('role') or 'admin'),
            tenant_id=admin.get('tenant_id'),
            action='admin_reset_password',
            target=f'user:{target_uname}',
        )
        create_notification_bg(
            session_factory,
            tenant_id=target_tid,
            recipient_user_id=target_uid,
            category='permission',
            title='登录密码已被管理员重置',
            content='系统管理员已重置您的账号登录密码，请使用新密码重新登录并及时修改。',
            related_type='security',
            link_path='/change-password',
        )
        return {'ok': True, 'message': f'已重置账号「{target_uname}」的登录密码'}

    @router.post('/logout')
    def logout(user_payload: Optional[dict] = Depends(auth_mod.get_optional_user)):
        """幂等退出登录：仅对有效管理员清理本人未入库 AI 临时候选与缓存，绝不阻塞退出。"""
        cleared = 0
        if (
            user_payload is not None
            and user_payload.get('role') == 'admin'
            and str(user_payload.get('sub') or '').strip()
        ):
            from backend.services.policy_discovery import (
                clear_ai_pending_candidates,
                flush_pending_cache_deletes,
            )
            owner_sub = str(user_payload['sub']).strip()
            session = session_factory()
            try:
                cleared = clear_ai_pending_candidates(session, owner_sub=owner_sub)
                session.commit()
                flush_pending_cache_deletes(session)
            except Exception:
                session.rollback()
                cleared = 0
            finally:
                session.close()
        return {'ok': True, 'cleared_ai_candidates': cleared}

    return router