# -*- coding: utf-8 -*-
"""C9.5 · 全链路 LLM Token 用量与参考成本落库服务（独立短会话 + 不阻断异常守卫）。"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import logging
import threading
import time
from typing import Any, Callable, Optional

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from backend.models import LlmUsageLog
from core.llm_gateway import _resolve_model_pricing

_logger = logging.getLogger(__name__)

VALID_USAGE_MODULES = frozenset({
    'interpretation', 'qa', 'enterprise_intake', 'policy_discovery', 'other',
})
USAGE_MODULE_LABELS: dict[str, str] = {
    'interpretation': '五段式政策解读',
    'qa': '可溯源政策问答',
    'enterprise_intake': '企业智能建档',
    'policy_discovery': 'AI 政策发现',
    'other': '其他模块',
}
USAGE_PRICING_DISCLAIMER = (
    '费用基于 config/models.yaml 公开或内部参考单价估算，未配置单价的模型仅统计 Token，实际以网关账单为准。'
)

_USAGE_DB_WRITE_LOCK = threading.Lock()
_USAGE_SQLITE_RETRY_DELAYS = (0.05, 0.15, 0.3)


def _safe_decimal_or_none(raw_val: Any) -> Optional[Decimal]:
    if raw_val is None or isinstance(raw_val, bool):
        return None
    try:
        dec = Decimal(str(raw_val).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    return dec if dec.is_finite() else None


def _resolve_db_bind(session_or_bind: Any) -> Any:
    if session_or_bind is None:
        return None
    if hasattr(session_or_bind, 'get_bind'):
        try:
            return session_or_bind.get_bind()
        except Exception:
            return None
    if hasattr(session_or_bind, 'dialect'):
        return session_or_bind
    return None


def _normalize_module(module: Optional[str]) -> str:
    clean = str(module or 'other').strip().lower()
    return clean if clean in VALID_USAGE_MODULES else 'other'


def _normalize_target_id(module: str, target_id: Optional[str]) -> Optional[str]:
    if module == 'enterprise_intake':
        # 隐私保护：智能建档不落库企业名称/简介等敏感标识
        return None
    if target_id is None:
        return None
    clean = str(target_id).strip()
    return clean[:64] if clean else None


def _build_usage_writer(
    db_bind: Any,
    *,
    tenant_id: int,
    user_id: Optional[int],
    module: str,
    target_id: Optional[str],
) -> Callable[[dict[str, Any]], None]:
    """构造独立短生命周期 Session 的线程安全用量落库函数（绝不捕获外层 session）。"""
    usage_session_factory = sessionmaker(
        bind=db_bind,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    dialect_name = str(getattr(getattr(db_bind, 'dialect', None), 'name', '') or '').lower()
    is_sqlite = dialect_name == 'sqlite'
    clean_module = _normalize_module(module)
    clean_target = _normalize_target_id(clean_module, target_id)
    eff_tenant_id = int(tenant_id)
    eff_user_id = int(user_id) if user_id is not None else None

    def _write_once(payload: dict[str, Any]) -> None:
        raw_cost = _safe_decimal_or_none(payload.get('estimated_cost'))
        pricing_matched = bool(payload.get('pricing_matched')) and raw_cost is not None
        cost_val = (
            raw_cost.quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP)
            if pricing_matched and raw_cost is not None
            else None
        )
        pt = max(0, int(payload.get('prompt_tokens') or 0))
        ct = max(0, int(payload.get('completion_tokens') or 0))
        raw_tot = payload.get('total_tokens')
        tot = max(0, int(raw_tot if raw_tot is not None else (pt + ct)))
        call_type = str(payload.get('call_type') or 'chat').strip()[:16] or 'chat'
        model_name = str(payload.get('model_name') or 'unknown').strip()[:128] or 'unknown'
        currency = str(payload.get('currency') or 'CNY').strip().upper()[:12] or 'CNY'
        usage_est = bool(payload.get('usage_estimated', False))

        sess = usage_session_factory()
        try:
            sess.add(
                LlmUsageLog(
                    tenant_id=eff_tenant_id,
                    user_id=eff_user_id,
                    module=clean_module,
                    target_id=clean_target,
                    call_type=call_type,
                    model_name=model_name,
                    prompt_tokens=pt,
                    completion_tokens=ct,
                    total_tokens=tot,
                    estimated_cost=cost_val,
                    currency=currency,
                    pricing_matched=pricing_matched,
                    usage_estimated=usage_est,
                )
            )
            sess.commit()
        except Exception:
            sess.rollback()
            raise
        finally:
            sess.close()

    def _hook(event: dict[str, Any]) -> None:
        if not isinstance(event, dict):
            return
        try:
            if not is_sqlite:
                _write_once(event)
                return
            attempts = len(_USAGE_SQLITE_RETRY_DELAYS) + 1
            for idx in range(attempts):
                try:
                    with _USAGE_DB_WRITE_LOCK:
                        _write_once(event)
                    return
                except OperationalError as op_exc:
                    msg_cf = str(op_exc or '').lower()
                    is_lock_err = ('locked' in msg_cf) or ('busy' in msg_cf)
                    if is_lock_err and idx < len(_USAGE_SQLITE_RETRY_DELAYS):
                        time.sleep(_USAGE_SQLITE_RETRY_DELAYS[idx])
                        continue
                    raise
        except Exception as exc:
            _logger.debug('C9.5 usage_hook 落库跳过（module=%s, target=%s）: %s', clean_module, clean_target, exc)

    return _hook


def attach_llm_usage_hook(
    client: Any,
    session_or_bind: Any,
    *,
    tenant_id: Optional[int],
    user_id: Optional[int] = None,
    module: str = 'other',
    target_id: Optional[str] = None,
) -> bool:
    """为 LLMClient 挂载独立短会话用量钩子；不支持 set_usage_hook 的 Mock 返回 False。"""
    if client is None or not callable(getattr(client, 'set_usage_hook', None)):
        return False
    if tenant_id is None:
        return False
    db_bind = _resolve_db_bind(session_or_bind)
    if db_bind is None:
        return False
    hook = _build_usage_writer(
        db_bind,
        tenant_id=int(tenant_id),
        user_id=user_id,
        module=module,
        target_id=target_id,
    )
    try:
        client.set_usage_hook(hook)
        return True
    except Exception:
        return False


def record_usage_fallback(
    session_or_bind: Any,
    llm_resp: Any,
    *,
    tenant_id: Optional[int],
    user_id: Optional[int] = None,
    module: str = 'other',
    target_id: Optional[str] = None,
    model_name: Optional[str] = None,
    call_type: str = 'chat',
) -> bool:
    """兼容单测中未继承 LLMClient 的简化 Mock 桩，按响应 Token 补记（不与 usage_hook 重复双记）。"""
    if tenant_id is None or llm_resp is None:
        return False
    db_bind = _resolve_db_bind(session_or_bind)
    if db_bind is None:
        return False

    raw_pt: Any = None
    raw_ct: Any = None
    resp_model: Any = None
    if isinstance(llm_resp, dict):
        raw_pt = llm_resp.get('prompt_tokens')
        raw_ct = llm_resp.get('completion_tokens')
        resp_model = llm_resp.get('model') or llm_resp.get('model_name')
    else:
        raw_pt = getattr(llm_resp, 'prompt_tokens', None)
        raw_ct = getattr(llm_resp, 'completion_tokens', None)
        resp_model = getattr(llm_resp, 'model', None) or getattr(llm_resp, 'model_name', None)

    if raw_pt is None and raw_ct is None:
        return False

    pt = max(0, int(raw_pt or 0))
    ct = max(0, int(raw_ct or 0))
    eff_model = str(resp_model or model_name or 'unknown').strip()[:128] or 'unknown'
    p_in, p_out, matched, currency = _resolve_model_pricing({}, eff_model)
    if matched and p_in is not None and p_out is not None:
        cost_dec: Optional[Decimal] = (
            (Decimal(pt) * p_in + Decimal(ct) * p_out) / Decimal('1000')
        ).quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP)
    else:
        cost_dec = None

    writer = _build_usage_writer(
        db_bind,
        tenant_id=int(tenant_id),
        user_id=user_id,
        module=module,
        target_id=target_id,
    )
    writer({
        'model_name': eff_model,
        'call_type': call_type,
        'prompt_tokens': pt,
        'completion_tokens': ct,
        'total_tokens': pt + ct,
        'estimated_cost': format(cost_dec, 'f') if cost_dec is not None else None,
        'currency': currency,
        'pricing_matched': matched,
        'usage_estimated': False,
    })
    return True
