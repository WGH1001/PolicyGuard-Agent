# -*- coding: utf-8 -*-
"""根据当前登录用户的个人模型配置（UserModelConfig）解析可用 LLM 客户端的共享辅助模块。"""
from typing import Optional

from backend.models import User, UserModelConfig
from backend.services.llm_usage import load_global_pricing_map
from backend.utils.crypto import decrypt_api_key
from core import llm_gateway as _llm_gateway_mod


def _load_client_for_user(
    session_factory,
    *,
    user_id: Optional[int] = None,
    username: Optional[str] = None,
):
    """按 user_id 或 username 读取启用的 UserModelConfig 并构造 LLMClient（未配置/停用/异常均返 None）。"""
    if session_factory is None:
        return None
    if user_id is None and not username:
        return None

    session = session_factory()
    try:
        resolved_uid = user_id
        if resolved_uid is None:
            db_user = session.query(User).filter_by(username=username).first()
            if db_user is None:
                return None
            resolved_uid = db_user.id
        cfg = session.query(UserModelConfig).filter_by(user_id=int(resolved_uid)).first()
        if cfg is None or not bool(cfg.enabled):
            return None
        base_url = str(cfg.base_url or '').strip()
        cipher_text = str(cfg.api_key_cipher or '').strip()
        model_flash = str(cfg.model_flash or '').strip()
        model_flagship = str(cfg.model_flagship or model_flash).strip() or model_flash
        supports_effort = bool(cfg.supports_reasoning_effort)
        fp_in = getattr(cfg, 'flash_prompt_price_per_m', None)
        fp_out = getattr(cfg, 'flash_completion_price_per_m', None)
        gp_in = getattr(cfg, 'flagship_prompt_price_per_m', None)
        gp_out = getattr(cfg, 'flagship_completion_price_per_m', None)
        global_pricing = load_global_pricing_map(session)
    except Exception:
        return None
    finally:
        session.close()

    if not base_url or not cipher_text or not model_flash:
        return None

    try:
        plain_key = decrypt_api_key(cipher_text)
        return _llm_gateway_mod.build_client_from_user_config(
            base_url=base_url,
            api_key=plain_key,
            model_flash=model_flash,
            model_flagship=model_flagship,
            supports_reasoning_effort=supports_effort,
            flash_prompt_price_per_m=fp_in,
            flash_completion_price_per_m=fp_out,
            flagship_prompt_price_per_m=gp_in,
            flagship_completion_price_per_m=gp_out,
            global_pricing=global_pricing,
        )
    except Exception:
        return None


def resolve_user_llm_client(session_factory, user_payload: Optional[dict]):
    """读取用户启用的个人大模型配置（未登录、未配置、已停用或异常均静默返回 None，由调用方回退系统网关）。"""
    if not user_payload or not isinstance(user_payload, dict):
        return None
    username = str(user_payload.get('sub') or user_payload.get('username') or '').strip()
    if not username:
        return None
    return _load_client_for_user(session_factory, username=username)


def resolve_user_llm_client_by_user_id(session_factory, user_id: Optional[int]):
    """按用户 ID 读取其启用的个人大模型配置（后台任务链路可复用，无或停用返 None）。"""
    if user_id is None:
        return None
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return None
    return _load_client_for_user(session_factory, user_id=uid)
