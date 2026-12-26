# -*- coding: utf-8 -*-
"""C8.5b · 多类型通知中心服务（个人+租户双隔离、best-effort、隐私脱敏、去重）。

硬约束：
1. 所有读取与已读操作强制限定 tenant_id == token.tenant_id AND recipient_user_id == token.uid；
2. 通知正文统一经 core/privacy_sanitizer.py 脱敏，并额外清除密码/Token/API Key 字面量；
3. 业务服务内写入一律走 SAVEPOINT（begin_nested）+ 异常兜底 warning，绝不回滚主业务事务；
4. 解读入队发给平台主租户（tenant_id=1）审核员的通知仅含政策标题与审核引导，严禁暴露企业私有信息；
5. 审结通知仅投递原企业所属租户内的活跃用户/发起人。
"""
from __future__ import annotations

from datetime import datetime
import logging
import re
from typing import Any, Optional
import uuid

from sqlalchemy.orm import Session

from backend.models import User, UserNotification
from backend.services.enterprise import EnterpriseServiceError
from core.privacy_sanitizer import sanitize_text

logger = logging.getLogger(__name__)

NOTIFICATION_CATEGORIES = ('task_progress', 'permission', 'review', 'policy_change', 'other')

_SECRET_KV_RE = re.compile(
    r'(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?token|authorization)\s*[:=]\s*[^\s,;，；]+'
)
_CN_SECRET_RE = re.compile(r'(密码|口令|密钥|令牌)\s*[:：=是为]\s*[^\s,;，；。]+')
_BEARER_RE = re.compile(r'(?i)\bBearer\s+[A-Za-z0-9._\-]+')
_SK_KEY_RE = re.compile(r'\bsk-[A-Za-z0-9_\-]{8,}\b')


def sanitize_notification_text(raw: Optional[str], *, max_len: int = 500) -> str:
    text = str(raw or '').strip()
    if not text:
        return ''
    text, _ = sanitize_text(text, mask_contacts=True)
    text = _BEARER_RE.sub('Bearer ***', text)
    text = _SK_KEY_RE.sub('***', text)
    text = _SECRET_KV_RE.sub(lambda m: f'{m.group(1)}=***', text)
    text = _CN_SECRET_RE.sub(lambda m: f'{m.group(1)}：***', text)
    return text[:max_len]


def _serialize_notification(row: UserNotification) -> dict[str, Any]:
    return {
        'notification_id': row.notification_id,
        'category': row.category,
        'title': row.title,
        'content': row.content,
        'related_type': row.related_type,
        'link_path': row.link_path,
        'is_read': bool(row.is_read),
        'read_at': row.read_at.isoformat() if row.read_at else None,
        'created_at': row.created_at.isoformat() if row.created_at else None,
    }


def resolve_active_user_id(
    session: Session,
    tenant_id: Optional[int],
    username: Optional[str],
) -> Optional[int]:
    clean_name = (username or '').strip()
    if not clean_name:
        return None
    q = session.query(User.id).filter(User.username == clean_name, User.is_active.is_(True))
    if tenant_id is not None:
        uid = q.filter(User.tenant_id == int(tenant_id)).scalar()
        if uid is not None:
            return int(uid)
        return None
    uid = q.scalar()
    return int(uid) if uid is not None else None


def create_notification_safe(
    session: Session,
    *,
    tenant_id: int,
    recipient_user_id: int,
    category: str,
    title: str,
    content: str,
    related_type: Optional[str] = None,
    related_id: Optional[str] = None,
    link_path: Optional[str] = None,
    dedupe_key: Optional[str] = None,
) -> bool:
    """在 SAVEPOINT 内 best-effort 写一条通知；任何失败仅记 warning 不阻断主业务。"""
    if category not in NOTIFICATION_CATEGORIES:
        category = 'other'
    safe_title = sanitize_notification_text(title, max_len=160) or '系统通知'
    safe_content = sanitize_notification_text(content, max_len=800) or safe_title
    clean_dedupe = (dedupe_key or '').strip()[:128] or None
    clean_link = (link_path or '').strip()[:256] or None
    if clean_link and not clean_link.startswith('/'):
        clean_link = None
    try:
        with session.begin_nested():
            if clean_dedupe is not None:
                exists = (
                    session.query(UserNotification.id)
                    .filter(
                        UserNotification.tenant_id == int(tenant_id),
                        UserNotification.recipient_user_id == int(recipient_user_id),
                        UserNotification.dedupe_key == clean_dedupe,
                    )
                    .first()
                )
                if exists is not None:
                    return False
            session.add(UserNotification(
                notification_id=f'ntf_{uuid.uuid4().hex[:16]}',
                tenant_id=int(tenant_id),
                recipient_user_id=int(recipient_user_id),
                category=category,
                title=safe_title,
                content=safe_content,
                related_type=(related_type or '').strip()[:32] or None,
                related_id=(related_id or '').strip()[:64] or None,
                link_path=clean_link,
                dedupe_key=clean_dedupe,
                is_read=False,
                created_at=datetime.now(),
            ))
            session.flush()
        return True
    except Exception as exc:
        logger.warning('写入用户通知失败（已降级忽略）：%s', type(exc).__name__)
        return False


def create_notification_bg(session_factory, **kwargs) -> bool:
    """在独立短会话内 best-effort 写一条通知（供路由提交后调用）。"""
    session = session_factory()
    try:
        ok = create_notification_safe(session, **kwargs)
        if ok:
            session.commit()
        return ok
    except Exception as exc:
        try:
            session.rollback()
        except Exception:
            pass
        logger.warning('后台写入用户通知失败（已降级忽略）：%s', type(exc).__name__)
        return False
    finally:
        try:
            session.close()
        except Exception:
            pass


def notify_by_username_safe(
    session: Session,
    *,
    tenant_id: int,
    username: Optional[str],
    category: str,
    title: str,
    content: str,
    related_type: Optional[str] = None,
    related_id: Optional[str] = None,
    link_path: Optional[str] = None,
    dedupe_key: Optional[str] = None,
) -> bool:
    try:
        uid = resolve_active_user_id(session, tenant_id, username)
        if uid is None:
            return False
        resolved_dedupe = dedupe_key.format(uid=uid) if dedupe_key and '{uid}' in dedupe_key else dedupe_key
        return create_notification_safe(
            session,
            tenant_id=int(tenant_id),
            recipient_user_id=uid,
            category=category,
            title=title,
            content=content,
            related_type=related_type,
            related_id=related_id,
            link_path=link_path,
            dedupe_key=resolved_dedupe,
        )
    except Exception as exc:
        logger.warning('按用户名发送通知失败（已降级忽略）：%s', type(exc).__name__)
        return False


def notify_review_enqueued_safe(
    session: Session,
    *,
    source_tenant_id: int,
    policy_title: str,
    review_code: Optional[str] = None,
) -> int:
    """解读校验未通过入队复核时，通知同租户与平台主租户（tenant_id=1）活跃审核员/管理员。

    隐私红线：内容严禁包含发起方企业名称或其他租户私有信息，仅含政策标题与审核引导。
    """
    sent = 0
    try:
        target_tenants = {int(source_tenant_id), 1}
        reviewers = (
            session.query(User.id, User.tenant_id)
            .filter(
                User.tenant_id.in_(list(target_tenants)),
                User.role.in_(('reviewer', 'admin')),
                User.is_active.is_(True),
            )
            .all()
        )
        seen_uids: set[int] = set()
        safe_pol_title = sanitize_notification_text(policy_title, max_len=100) or '相关政策'
        title = '待人工复核：政策解读引文需核验'
        content = f'政策《{safe_pol_title}》的自动解读未通过引用核验闸门，已进入人工复核队列，请前往核验引用切片与事实标注。'
        for uid, u_tid in reviewers:
            if int(uid) in seen_uids:
                continue
            seen_uids.add(int(uid))
            dedupe = f'rev_enq:{int(u_tid)}:{int(uid)}:{review_code or ""}' if review_code else None
            if create_notification_safe(
                session,
                tenant_id=int(u_tid),
                recipient_user_id=int(uid),
                category='review',
                title=title,
                content=content,
                related_type='review',
                related_id=review_code,
                link_path='/admin/review',
                dedupe_key=dedupe,
            ):
                sent += 1
    except Exception as exc:
        logger.warning('发送复核入队通知失败（已降级忽略）：%s', type(exc).__name__)
    return sent


def notify_review_resolved_safe(
    session: Session,
    *,
    target_tenant_id: int,
    creator_username: Optional[str],
    policy_title: str,
    action: str,
    review_code: Optional[str] = None,
    policy_id: Optional[str] = None,
) -> int:
    """审结通知：仅投递给原企业所属租户内的创建人或活跃业务用户，严禁跨租户投递。"""
    sent = 0
    try:
        tid = int(target_tenant_id)
        safe_pol_title = sanitize_notification_text(policy_title, max_len=100) or '相关政策'
        if action == 'approve':
            title = '解读复核已通过并发布'
            content = f'政策《{safe_pol_title}》的解读已通过人工复核并正式发布，可前往详情页查阅。'
        elif action == 'reject':
            title = '解读复核已驳回'
            content = f'政策《{safe_pol_title}》的解读未通过人工复核，已退回处理。'
        else:
            title = '解读复核已退回修订'
            content = f'政策《{safe_pol_title}》的解读需要进一步修订后重新核验。'

        link_path = f'/policies/{policy_id}' if policy_id else '/policies'
        recipients: list[int] = []
        creator_uid = resolve_active_user_id(session, tid, creator_username)
        if creator_uid is not None:
            recipients.append(creator_uid)
        if not recipients:
            rows = (
                session.query(User.id)
                .filter(User.tenant_id == tid, User.is_active.is_(True))
                .all()
            )
            recipients = [int(r[0]) for r in rows]

        for uid in dict.fromkeys(recipients):
            if create_notification_safe(
                session,
                tenant_id=tid,
                recipient_user_id=uid,
                category='review',
                title=title,
                content=content,
                related_type='review',
                related_id=review_code,
                link_path=link_path,
                dedupe_key=f'rev_res:{tid}:{uid}:{review_code}:{action}' if review_code else None,
            ):
                sent += 1
    except Exception as exc:
        logger.warning('发送审结通知失败（已降级忽略）：%s', type(exc).__name__)
    return sent


def notify_watchlist_inactive_safe(
    session: Session,
    *,
    tenant_id: int,
    policy_id: str,
    policy_title: str,
    policy_status: str,
    actor_username: Optional[str] = None,
) -> int:
    """关注台账关联政策非 active 时发送去重提醒。"""
    sent = 0
    try:
        tid = int(tenant_id)
        safe_pol_title = sanitize_notification_text(policy_title, max_len=100) or '已关注政策'
        title = '关注政策状态变更提醒'
        content = f'您关注的政策《{safe_pol_title}》当前处于非现行状态（[状态:{policy_status}]），请及时前往台账核对。'
        recipients: list[int] = []
        if actor_username:
            actor_uid = resolve_active_user_id(session, tid, actor_username)
            if actor_uid is not None:
                recipients.append(actor_uid)
        if not recipients:
            rows = (
                session.query(User.id)
                .filter(User.tenant_id == tid, User.is_active.is_(True))
                .all()
            )
            recipients = [int(r[0]) for r in rows]
        for uid in dict.fromkeys(recipients):
            if create_notification_safe(
                session,
                tenant_id=tid,
                recipient_user_id=uid,
                category='other',
                title=title,
                content=content,
                related_type='watchlist',
                related_id=policy_id,
                link_path='/watchlist',
                dedupe_key=f'wl_inactive:{tid}:{uid}:{policy_id}:{policy_status}',
            ):
                sent += 1
    except Exception as exc:
        logger.warning('发送台账政策变更通知失败（已降级忽略）：%s', type(exc).__name__)
    return sent


def notify_calendar_urgent_safe(
    session: Session,
    *,
    tenant_id: int,
    obligation_id: int,
    policy_title: str,
    remind_level: str,
    actor_username: Optional[str] = None,
) -> int:
    """申报日历出现 T-1 / T-3 / overdue 紧急待办时按 dedupe_key 去重提醒。"""
    if remind_level not in ('T-1', 'T-3', 'overdue'):
        return 0
    sent = 0
    try:
        tid = int(tenant_id)
        safe_title = sanitize_notification_text(policy_title, max_len=100) or '申报事项'
        level_label = {'T-1': '明日/今日截止', 'T-3': '3日内截止', 'overdue': '已逾期'}.get(remind_level, remind_level)
        title = f'申报日历紧急提醒（{level_label}）'
        content = f'事项《{safe_title}》当前处于「{level_label}」阶段，请尽快前往申报日历核对办理进度。'
        recipients: list[int] = []
        if actor_username:
            actor_uid = resolve_active_user_id(session, tid, actor_username)
            if actor_uid is not None:
                recipients.append(actor_uid)
        if not recipients:
            rows = (
                session.query(User.id)
                .filter(User.tenant_id == tid, User.is_active.is_(True))
                .all()
            )
            recipients = [int(r[0]) for r in rows]
        for uid in dict.fromkeys(recipients):
            if create_notification_safe(
                session,
                tenant_id=tid,
                recipient_user_id=uid,
                category='other',
                title=title,
                content=content,
                related_type='calendar',
                related_id=str(obligation_id),
                link_path='/calendar',
                dedupe_key=f'cal_urgent:{tid}:{uid}:{obligation_id}:{remind_level}',
            ):
                sent += 1
    except Exception as exc:
        logger.warning('发送日历紧急通知失败（已降级忽略）：%s', type(exc).__name__)
    return sent


def list_notifications(
    session: Session,
    tenant_id: int,
    recipient_user_id: int,
    *,
    category: Optional[str] = None,
    unread_only: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    tid = int(tenant_id)
    uid = int(recipient_user_id)
    if page < 1 or page_size < 1 or page_size > 100:
        raise EnterpriseServiceError(422, 'invalid_pagination', '分页参数非法：page >= 1 且 1 <= page_size <= 100')
    cat_filter = (category or '').strip() or None
    if cat_filter is not None and cat_filter not in NOTIFICATION_CATEGORIES:
        raise EnterpriseServiceError(422, 'invalid_notification_category', f'不支持的通知分类：{cat_filter}')

    base = session.query(UserNotification).filter(
        UserNotification.tenant_id == tid,
        UserNotification.recipient_user_id == uid,
    )
    unread_rows = base.filter(UserNotification.is_read.is_(False)).with_entities(UserNotification.category).all()
    cat_counts = {c: 0 for c in NOTIFICATION_CATEGORIES}
    for (c,) in unread_rows:
        if c in cat_counts:
            cat_counts[c] += 1
    unread_count = len(unread_rows)

    q = base
    if cat_filter is not None:
        q = q.filter(UserNotification.category == cat_filter)
    if unread_only:
        q = q.filter(UserNotification.is_read.is_(False))

    total = int(q.count())
    rows = (
        q.order_by(UserNotification.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        'unread_count': unread_count,
        'category_counts': cat_counts,
        'total': total,
        'items': [_serialize_notification(r) for r in rows],
    }


def mark_notification_read(
    session: Session,
    tenant_id: int,
    recipient_user_id: int,
    notification_id: str,
) -> dict[str, Any]:
    row = (
        session.query(UserNotification)
        .filter(
            UserNotification.notification_id == (notification_id or '').strip(),
            UserNotification.tenant_id == int(tenant_id),
            UserNotification.recipient_user_id == int(recipient_user_id),
        )
        .first()
    )
    if row is None:
        raise EnterpriseServiceError(404, 'notification_not_found', '通知不存在或无权访问')
    if not row.is_read:
        row.is_read = True
        row.read_at = datetime.now()
        session.flush()
    return _serialize_notification(row)


def mark_all_notifications_read(
    session: Session,
    tenant_id: int,
    recipient_user_id: int,
    *,
    category: Optional[str] = None,
) -> dict[str, Any]:
    tid = int(tenant_id)
    uid = int(recipient_user_id)
    cat_filter = (category or '').strip() or None
    if cat_filter is not None and cat_filter not in NOTIFICATION_CATEGORIES:
        raise EnterpriseServiceError(422, 'invalid_notification_category', f'不支持的通知分类：{cat_filter}')

    q = session.query(UserNotification).filter(
        UserNotification.tenant_id == tid,
        UserNotification.recipient_user_id == uid,
        UserNotification.is_read.is_(False),
    )
    if cat_filter is not None:
        q = q.filter(UserNotification.category == cat_filter)
    now = datetime.now()
    updated = int(q.update({'is_read': True, 'read_at': now}, synchronize_session=False))
    session.flush()
    remaining = int(
        session.query(UserNotification)
        .filter(
            UserNotification.tenant_id == tid,
            UserNotification.recipient_user_id == uid,
            UserNotification.is_read.is_(False),
        )
        .count()
    )
    return {'updated': updated, 'unread_count': remaining}
