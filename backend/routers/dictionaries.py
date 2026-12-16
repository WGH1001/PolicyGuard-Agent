# -*- coding: utf-8 -*-
"""C8.5b · 字典管理路由（读登录后可读当前租户，写仅限 admin）。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from backend import auth as auth_mod
from backend.schemas import (
    CoreDictionaryDetailOut,
    DictionaryCreateIn,
    DictionaryItemOut,
    DictionarySummaryOut,
    DictionaryUpdateIn,
)
from backend.services.dictionaries import (
    create_dictionary,
    get_dictionary_summary,
    list_core_dictionary_items,
    list_dictionaries,
    toggle_dictionary,
    update_dictionary,
)
from backend.services.enterprise import EnterpriseServiceError


def _raise_http(exc: EnterpriseServiceError) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail={'code': exc.code, 'message': exc.message},
    ) from exc


def create_dictionaries_router(session_factory) -> APIRouter:
    router = APIRouter(prefix='/api/dictionaries', tags=['dictionaries'])

    @router.get('/summary', response_model=DictionarySummaryOut)
    def dictionary_summary(
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        auth_mod.require_user(user_payload)
        session = session_factory()
        try:
            return get_dictionary_summary(session)
        finally:
            session.close()

    @router.get('/core/{kind}', response_model=CoreDictionaryDetailOut)
    def core_dictionary_detail(
        kind: str,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        auth_mod.require_user(user_payload)
        session = session_factory()
        try:
            return list_core_dictionary_items(session, kind)
        except EnterpriseServiceError as exc:
            _raise_http(exc)
        finally:
            session.close()

    @router.get('', response_model=list[DictionaryItemOut])
    def get_dictionaries(
        dict_type: Optional[str] = None,
        include_disabled: bool = False,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        user = auth_mod.require_user(user_payload)
        if user.get('tenant_id') is None:
            raise HTTPException(status_code=403, detail={'code': 'tenant_missing', 'message': '缺少租户上下文'})
        session = session_factory()
        try:
            return list_dictionaries(
                session,
                int(user['tenant_id']),
                dict_type=dict_type,
                include_disabled=include_disabled,
            )
        except EnterpriseServiceError as exc:
            _raise_http(exc)
        finally:
            session.close()

    @router.post('', response_model=DictionaryItemOut)
    def post_dictionary(
        body: DictionaryCreateIn,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        admin = auth_mod.require_admin(user_payload)
        session = session_factory()
        try:
            item = create_dictionary(
                session,
                int(admin['tenant_id']),
                dict_type=body.dict_type,
                code=body.code,
                label=body.label,
                description=body.description,
                sort_order=body.sort_order,
                actor=admin,
            )
            session.commit()
            return item
        except EnterpriseServiceError as exc:
            session.rollback()
            _raise_http(exc)
        finally:
            session.close()

    @router.put('/{dict_id}', response_model=DictionaryItemOut)
    def put_dictionary(
        dict_id: str,
        body: DictionaryUpdateIn,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        admin = auth_mod.require_admin(user_payload)
        session = session_factory()
        try:
            fields_set = body.model_fields_set
            item = update_dictionary(
                session,
                int(admin['tenant_id']),
                dict_id,
                label=body.label,
                description=body.description,
                has_description=('description' in fields_set),
                sort_order=body.sort_order,
                enabled=body.enabled,
                actor=admin,
            )
            session.commit()
            return item
        except EnterpriseServiceError as exc:
            session.rollback()
            _raise_http(exc)
        finally:
            session.close()

    @router.post('/{dict_id}/toggle', response_model=DictionaryItemOut)
    def post_toggle_dictionary(
        dict_id: str,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        admin = auth_mod.require_admin(user_payload)
        session = session_factory()
        try:
            item = toggle_dictionary(session, int(admin['tenant_id']), dict_id, actor=admin)
            session.commit()
            return item
        except EnterpriseServiceError as exc:
            session.rollback()
            _raise_http(exc)
        finally:
            session.close()

    return router
