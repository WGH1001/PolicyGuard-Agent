# -*- coding: utf-8 -*-
"""C9.5 / C9.10 · 全链路 LLM Token 用量、三级参考单价管理与历史未定价回补服务。"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import logging
import threading
import time
from typing import Any, Callable, Optional

from sqlalchemy import func, inspect
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from backend.models import LlmUsageLog, ModelPricingConfig
from core.llm_gateway import _resolve_model_pricing, get_effective_pricing_catalog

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
    '费用按「个人配置单价 > 管理员全局参考价表 > 系统默认参考价」逐模型估算'
    '（展示单位：元 / 百万 Tokens）；未配置单价的模型仅统计 Token，实际以网关账单为准。'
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


def format_decimal_plain(raw_val: Any) -> Optional[str]:
    """用 format(dec, 'f') 去尾零与末尾小数点，严禁 Decimal.normalize() 产生科学计数法。"""
    dec = _safe_decimal_or_none(raw_val)
    if dec is None:
        return None
    text = format(dec, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return '0' if text in ('', '-0') else text


def per_1k_to_per_m(raw_val: Any) -> Optional[Decimal]:
    dec = _safe_decimal_or_none(raw_val)
    if dec is None or dec < Decimal('0'):
        return None
    return dec * Decimal('1000')


def per_m_to_per_1k(raw_val: Any) -> Optional[Decimal]:
    dec = _safe_decimal_or_none(raw_val)
    if dec is None or dec < Decimal('0'):
        return None
    return dec / Decimal('1000')


def _to_non_negative_price(raw_val: Any, field_label: str) -> Decimal:
    dec = _safe_decimal_or_none(raw_val)
    if dec is None or dec < Decimal('0'):
        raise ValueError(f'{field_label} 必须为大于等于 0 的有限数值')
    return dec.quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP)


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


def _has_pricing_table(db_bind: Any) -> bool:
    if db_bind is None:
        return False
    try:
        return 'model_pricing_configs' in set(inspect(db_bind).get_table_names())
    except Exception:
        return False


def load_global_pricing_map(session_or_bind: Any) -> dict[str, Any]:
    """加载管理员全局模型参考价表并转换为 per_1k 结构（表不存在时静默返 {}）。"""
    db_bind = _resolve_db_bind(session_or_bind)
    if not _has_pricing_table(db_bind):
        return {}
    sf = sessionmaker(bind=db_bind, autocommit=False, autoflush=False, expire_on_commit=False)
    sess = sf()
    try:
        rows = sess.query(ModelPricingConfig).order_by(ModelPricingConfig.id.asc()).all()
        if not rows:
            return {}
        out: dict[str, Any] = {'currency': 'CNY'}
        for r in rows:
            p_in_1k = per_m_to_per_1k(r.prompt_price_per_m)
            p_out_1k = per_m_to_per_1k(r.completion_price_per_m)
            if p_in_1k is None or p_out_1k is None:
                continue
            cur = str(r.currency or 'CNY').strip().upper()[:12] or 'CNY'
            out['currency'] = cur
            out[str(r.model_name).strip()] = {
                'prompt': format(p_in_1k, 'f'),
                'completion': format(p_out_1k, 'f'),
            }
        return out if len(out) > 1 else {}
    except Exception:
        return {}
    finally:
        sess.close()


def get_merged_pricing_view(session: Session) -> dict[str, Any]:
    """合并管理员全局单价表与 config/models.yaml 默认价，统一按「元 / 百万 Tokens」输出。"""
    catalog = get_effective_pricing_catalog()
    cat_currency = str(catalog.get('currency') or 'CNY').strip().upper()[:12] or 'CNY'
    cat_models: dict[str, dict[str, str]] = (
        catalog.get('models') if isinstance(catalog.get('models'), dict) else {}
    )
    yaml_by_cf: dict[str, dict[str, str]] = {}
    for m_name, entry in cat_models.items():
        if not isinstance(entry, dict):
            continue
        p_in_m = per_1k_to_per_m(entry.get('prompt'))
        p_out_m = per_1k_to_per_m(entry.get('completion'))
        if p_in_m is None or p_out_m is None:
            continue
        yaml_by_cf[str(m_name).strip().lower()] = {
            'model_name': str(m_name).strip(),
            'prompt_price_per_m': format_decimal_plain(p_in_m) or '0',
            'completion_price_per_m': format_decimal_plain(p_out_m) or '0',
            'prompt_per_1k': format(Decimal(str(entry.get('prompt'))), 'f'),
            'completion_per_1k': format(Decimal(str(entry.get('completion'))), 'f'),
        }

    custom_rows: list[ModelPricingConfig] = []
    if _has_pricing_table(_resolve_db_bind(session)):
        custom_rows = session.query(ModelPricingConfig).order_by(ModelPricingConfig.model_name.asc()).all()

    merged_by_cf: dict[str, dict[str, Any]] = {}
    for cf, y_info in yaml_by_cf.items():
        merged_by_cf[cf] = {
            'model_name': y_info['model_name'],
            'prompt_price_per_m': y_info['prompt_price_per_m'],
            'completion_price_per_m': y_info['completion_price_per_m'],
            'currency': cat_currency,
            'source': 'yaml_default',
            'has_custom_override': False,
            'yaml_prompt_price_per_m': y_info['prompt_price_per_m'],
            'yaml_completion_price_per_m': y_info['completion_price_per_m'],
            'updated_by': None,
            'updated_at': None,
        }

    for row in custom_rows:
        cf = str(row.model_name_cf or row.model_name or '').strip().lower()
        y_info = yaml_by_cf.get(cf)
        merged_by_cf[cf] = {
            'model_name': str(row.model_name).strip(),
            'prompt_price_per_m': format_decimal_plain(row.prompt_price_per_m) or '0',
            'completion_price_per_m': format_decimal_plain(row.completion_price_per_m) or '0',
            'currency': str(row.currency or cat_currency).strip().upper()[:12] or cat_currency,
            'source': 'custom',
            'has_custom_override': True,
            'yaml_prompt_price_per_m': y_info['prompt_price_per_m'] if y_info else None,
            'yaml_completion_price_per_m': y_info['completion_price_per_m'] if y_info else None,
            'updated_by': row.updated_by,
            'updated_at': row.updated_at.isoformat() if row.updated_at else None,
        }

    items = sorted(merged_by_cf.values(), key=lambda x: (0 if x['has_custom_override'] else 1, x['model_name'].lower()))
    return {
        'currency': cat_currency,
        'unit': '元 / 百万 Tokens',
        'items': items,
        'by_cf': merged_by_cf,
        'yaml_by_cf': yaml_by_cf,
    }


def backfill_unpriced_usage_logs(
    session: Session,
    *,
    model_name_cf: str,
    prompt_price_per_m: Decimal,
    completion_price_per_m: Decimal,
    currency: str = 'CNY',
) -> int:
    """安全回补：仅更新同模型名（大小写不敏感）且 pricing_matched IS FALSE AND estimated_cost IS NULL 的记录。"""
    clean_cf = (model_name_cf or '').strip().lower()
    if not clean_cf:
        return 0
    clean_cur = str(currency or 'CNY').strip().upper()[:12] or 'CNY'
    target_rows = (
        session.query(LlmUsageLog)
        .filter(
            func.lower(LlmUsageLog.model_name) == clean_cf,
            LlmUsageLog.pricing_matched.is_(False),
            LlmUsageLog.estimated_cost.is_(None),
        )
        .all()
    )
    updated = 0
    for r in target_rows:
        pt = max(0, int(r.prompt_tokens or 0))
        ct = max(0, int(r.completion_tokens or 0))
        cost_dec = (
            (Decimal(pt) * prompt_price_per_m + Decimal(ct) * completion_price_per_m)
            / Decimal('1000000')
        ).quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP)
        r.estimated_cost = cost_dec
        r.pricing_matched = True
        r.currency = clean_cur
        updated += 1
    return updated


def upsert_global_model_pricing(
    session: Session,
    *,
    model_name: str,
    prompt_price_per_m: Any,
    completion_price_per_m: Any,
    currency: str = 'CNY',
    backfill_unpriced: bool = False,
    updated_by: str = 'admin',
) -> dict[str, Any]:
    """幂等新增/更新全局模型参考单价（元 / 百万 Tokens），可选安全回补历史未定价记录。"""
    clean_name = str(model_name or '').strip()
    if not clean_name or len(clean_name) > 128:
        raise ValueError('模型名称长度须为 1~128 个字符')
    clean_cf = clean_name.lower()
    p_in_m = _to_non_negative_price(prompt_price_per_m, '输入单价')
    p_out_m = _to_non_negative_price(completion_price_per_m, '输出单价')
    clean_cur = str(currency or 'CNY').strip().upper()[:12] or 'CNY'
    now = datetime.now()

    row = (
        session.query(ModelPricingConfig)
        .filter(ModelPricingConfig.model_name_cf == clean_cf)
        .first()
    )
    if row is None:
        row = ModelPricingConfig(
            model_name=clean_name,
            model_name_cf=clean_cf,
            prompt_price_per_m=p_in_m,
            completion_price_per_m=p_out_m,
            currency=clean_cur,
            updated_by=str(updated_by or 'admin')[:64],
            created_at=now,
            updated_at=now,
        )
        session.add(row)
    else:
        row.model_name = clean_name
        row.prompt_price_per_m = p_in_m
        row.completion_price_per_m = p_out_m
        row.currency = clean_cur
        row.updated_by = str(updated_by or 'admin')[:64]
        row.updated_at = now
    session.flush()

    backfilled_count = 0
    if backfill_unpriced:
        backfilled_count = backfill_unpriced_usage_logs(
            session,
            model_name_cf=clean_cf,
            prompt_price_per_m=p_in_m,
            completion_price_per_m=p_out_m,
            currency=clean_cur,
        )

    merged = get_merged_pricing_view(session)
    item = merged['by_cf'][clean_cf]
    return {
        'item': item,
        'backfilled_count': backfilled_count,
    }


def delete_global_model_pricing(
    session: Session,
    *,
    model_name: str,
) -> dict[str, Any]:
    """删除全局自定义模型单价覆盖；不存在时抛出 LookupError。"""
    clean_name = str(model_name or '').strip()
    clean_cf = clean_name.lower()
    row = (
        session.query(ModelPricingConfig)
        .filter(ModelPricingConfig.model_name_cf == clean_cf)
        .first()
    )
    if row is None:
        raise LookupError(f'未找到模型「{clean_name}」的全局自定义单价')
    deleted_name = str(row.model_name)
    session.delete(row)
    session.flush()

    merged = get_merged_pricing_view(session)
    y_info = merged['yaml_by_cf'].get(clean_cf)
    return {
        'ok': True,
        'model_name': deleted_name,
        'reverted_to_yaml_default': y_info is not None,
        'fallback_prompt_price_per_m': y_info['prompt_price_per_m'] if y_info else None,
        'fallback_completion_price_per_m': y_info['completion_price_per_m'] if y_info else None,
    }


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
    """为 LLMClient 挂载独立短会话用量钩子，并自动注入管理员全局参考单价表（Tier 2）。"""
    if client is None or not callable(getattr(client, 'set_usage_hook', None)):
        return False
    if tenant_id is None:
        return False
    db_bind = _resolve_db_bind(session_or_bind)
    if db_bind is None:
        return False
    set_global = getattr(client, 'set_global_pricing', None)
    if callable(set_global):
        try:
            set_global(load_global_pricing_map(db_bind))
        except Exception:
            pass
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
    """兼容单测中未继承 LLMClient 的简化 Mock 桩，按响应 Token 补记（自动融入全局参考价表）。"""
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
    global_pricing = load_global_pricing_map(db_bind)
    p_in, p_out, matched, currency = _resolve_model_pricing(
        {}, eff_model, global_pricing=global_pricing,
    )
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
