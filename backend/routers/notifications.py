# -*- coding: utf-8 -*-
"""C8.5b · 多类型通知中心路由（按 token.tenant_id + token.uid 严格隔离）。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from backend import auth as auth_mod
from backend.schemas import (
    NotificationListOut,
    NotificationOut,
    NotificationReadAllIn,
    NotificationReadAllOut,
)
from backend.services.enterprise import EnterpriseServiceError
from backend.services.notifications import (
    list_notifications,
    mark_all_notifications_read,
    mark_notification_read,
    resolve_active_user_id,
)


def _raise_http(exc: EnterpriseServiceError) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail={'code': exc.code, 'message': exc.message},
    ) from exc


def _resolve_actor_ids(session, user_payload: Optional[dict]) -> tuple[int, int]:
    user = auth_mod.require_user(user_payload)
    raw_tid = user.get('tenant_id')
    if raw_tid is None:
        raise HTTPException(
            status_code=403,
            detail={'code': 'tenant_missing', 'message': '当前账号缺少租户上下文'},
        )
    tid = int(raw_tid)
    raw_uid = user.get('uid')
    if raw_uid is not None:
        return tid, int(raw_uid)
    uid = resolve_active_user_id(session, tid, user.get('sub'))
    if uid is None:
        raise HTTPException(status_code=401, detail='无法解析当前用户身份')
    return tid, uid


def create_notifications_router(session_factory) -> APIRouter:
    router = APIRouter(prefix='/api/notifications', tags=['notifications'])

    @router.get('', response_model=NotificationListOut)
    def get_my_notifications(
        category: Optional[str] = None,
        unread_only: bool = False,
        page: int = 1,
        page_size: int = 20,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        session = session_factory()
        try:
            tid, uid = _resolve_actor_ids(session, user_payload)
            return list_notifications(
                session, tid, uid,
                category=category,
                unread_only=unread_only,
                page=page,
                page_size=page_size,
            )
        except EnterpriseServiceError as exc:
            _raise_http(exc)
        finally:
            session.close()

    @router.post('/read-all', response_model=NotificationReadAllOut)
    def read_all_my_notifications(
        body: Optional[NotificationReadAllIn] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        session = session_factory()
        try:
            tid, uid = _resolve_actor_ids(session, user_payload)
            res = mark_all_notifications_read(
                session, tid, uid,
                category=(body.category if body is not None else None),
            )
            session.commit()
            return res
        except EnterpriseServiceError as exc:
            session.rollback()
            _raise_http(exc)
        finally:
            session.close()

    @router.post('/{notification_id}/read', response_model=NotificationOut)
    def read_one_notification(
        notification_id: str,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        session = session_factory()
        try:
            tid, uid = _resolve_actor_ids(session, user_payload)
            res = mark_notification_read(session, tid, uid, notification_id)
            session.commit()
            return res
        except EnterpriseServiceError as exc:
            session.rollback()
            _raise_http(exc)
        finally:
            session.close()

    return router
