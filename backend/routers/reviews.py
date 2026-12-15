# -*- coding: utf-8 -*-
"""C5 · 人工复核队列路由（仅 reviewer / admin 可访问）。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from backend import auth as auth_mod
from backend.schemas import (
    ReviewDecisionIn,
    ReviewDecisionOut,
    ReviewListResponseOut,
    ReviewTaskDetailOut,
)
from backend.services import review as review_svc
from backend.services.enterprise import EnterpriseServiceError
from backend.services.review import ReviewGateFailedError


def create_reviews_router(session_factory) -> APIRouter:
    """构建 /api/reviews* 路由（严格限制 reviewer / admin）。"""
    router = APIRouter(prefix='/api/reviews', tags=['reviews'])

    @router.get('', response_model=ReviewListResponseOut)
    def list_reviews(
        status: Optional[str] = None,
        review_type: Optional[str] = None,
        policy_id: Optional[str] = None,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        auth_mod.require_reviewer(user_payload)
        with session_factory() as session:
            return review_svc.list_reviews(
                session,
                status=status,
                review_type=review_type,
                policy_id=policy_id,
            )

    @router.get('/{review_id}', response_model=ReviewTaskDetailOut)
    def get_review_detail(
        review_id: str,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        auth_mod.require_reviewer(user_payload)
        with session_factory() as session:
            try:
                return review_svc.get_review_detail(session, review_id)
            except EnterpriseServiceError as exc:
                raise HTTPException(
                    status_code=exc.status_code,
                    detail={'code': exc.code, 'message': exc.message},
                ) from exc

    @router.post('/{review_id}/decision', response_model=ReviewDecisionOut)
    def decide_review(
        review_id: str,
        body: ReviewDecisionIn,
        user_payload: Optional[dict] = Depends(auth_mod.get_optional_user),
    ):
        actor = auth_mod.require_reviewer(user_payload)
        with session_factory() as session:
            try:
                result = review_svc.decide_review(
                    session,
                    review_id,
                    body.action,
                    actor=actor,
                    note=body.note,
                    revised_payload=body.revised_payload,
                )
                session.commit()
                return result
            except ReviewGateFailedError as exc:
                # 改写未通过时必须保留更新后的错误清单与追加历史
                session.commit()
                raise HTTPException(
                    status_code=exc.status_code,
                    detail={
                        'code': exc.code,
                        'message': exc.message,
                        'errors': exc.errors,
                        'facts': exc.facts,
                    },
                ) from exc
            except EnterpriseServiceError as exc:
                session.rollback()
                raise HTTPException(
                    status_code=exc.status_code,
                    detail={'code': exc.code, 'message': exc.message},
                ) from exc

    return router
