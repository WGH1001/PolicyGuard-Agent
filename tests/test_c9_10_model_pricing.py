# -*- coding: utf-8 -*-
"""C9.10 · 自定义模型参考单价（元 / 百万 Tokens）、三级回落与安全回补专项测试（全离线）。"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine, inspect, text

from backend.models import AuditLog, LlmUsageLog, ModelPricingConfig, User, UserModelConfig
from backend.services.llm_usage import (
    attach_llm_usage_hook,
    format_decimal_plain,
    per_1k_to_per_m,
    per_m_to_per_1k,
    record_usage_fallback,
)
import backend.utils.user_llm as user_llm_mod
import core.llm_gateway as gw_mod
from core.llm_gateway import LLMClient, _resolve_model_pricing, build_client_from_user_config
from scripts.migrate_c9_10_model_pricing import migrate as migrate_c9_10

ROOT = Path(__file__).resolve().parents[1]


def _make_fake_openai_client(content: str, prompt_tokens: int, completion_tokens: int):
    usage = SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
    resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=usage,
    )

    class _FakeCompletions:
        def create(self, **kwargs):
            return resp

    class _FakeChat:
        completions = _FakeCompletions()

    return SimpleNamespace(chat=_FakeChat())


def test_decimal_conversion_and_no_scientific_notation():
    assert format_decimal_plain(Decimal('100')) == '100'
    assert format_decimal_plain(Decimal('100.000000')) == '100'
    assert format_decimal_plain(Decimal('2.000000')) == '2'
    assert format_decimal_plain(Decimal('0.028000')) == '0.028'
    assert format_decimal_plain(Decimal('0.000000')) == '0'
    assert format_decimal_plain(Decimal('0')) == '0'
    assert format_decimal_plain(Decimal('1000.500')) == '1000.5'
    assert format_decimal_plain(None) is None

    # 精确 ×1000 / ÷1000 无浮点尾差
    assert per_1k_to_per_m('0.002') == Decimal('2.000')
    assert per_1k_to_per_m('0.000028') == Decimal('0.028000')
    assert per_m_to_per_1k('100') == Decimal('0.1')
    assert per_m_to_per_1k('2.5') == Decimal('0.0025')
    assert format_decimal_plain(per_1k_to_per_m(per_m_to_per_1k('100'))) == '100'
    assert format_decimal_plain(per_1k_to_per_m(per_m_to_per_1k('0.028'))) == '0.028'


def test_three_tier_fallback_per_model_no_masking(monkeypatch):
    monkeypatch.setattr(
        gw_mod,
        'get_effective_pricing_catalog',
        lambda: {
            'currency': 'CNY',
            'models': {
                'YAML-Only': {'prompt': '0.003', 'completion': '0.009'},
                'Shared-Model': {'prompt': '0.010', 'completion': '0.020'},
            },
        },
    )

    tier1 = {
        'currency': 'CNY',
        'Flash-Custom': {'prompt': '0', 'completion': '0'},
    }
    tier2 = {
        'currency': 'CNY',
        'Flagship-Global': {'prompt': '0.005', 'completion': '0.015'},
        'Shared-Model': {'prompt': '0.004', 'completion': '0.008'},
    }

    # Tier 1 命中（且 0 元免费算力与未配置严格区分）
    p_in, p_out, matched, cur = _resolve_model_pricing(tier1, 'flash-custom', global_pricing=tier2)
    assert matched is True
    assert p_in == Decimal('0') and p_out == Decimal('0') and cur == 'CNY'

    # Tier 1 已有其他模型时，未命中的旗舰模型不得被截断，继续回落 Tier 2
    p_in, p_out, matched, _ = _resolve_model_pricing(tier1, 'flagship-global', global_pricing=tier2)
    assert matched is True
    assert p_in == Decimal('0.005') and p_out == Decimal('0.015')

    # Tier 2 覆盖 Tier 3
    p_in, p_out, matched, _ = _resolve_model_pricing(tier1, 'shared-model', global_pricing=tier2)
    assert matched is True
    assert p_in == Decimal('0.004') and p_out == Decimal('0.008')

    # Tier 1 与 Tier 2 均未命中，回落 Tier 3 models.yaml
    p_in, p_out, matched, _ = _resolve_model_pricing(tier1, 'yaml-only', global_pricing=tier2)
    assert matched is True
    assert p_in == Decimal('0.003') and p_out == Decimal('0.009')

    # 三级均未命中 -> 未配置
    p_in, p_out, matched, _ = _resolve_model_pricing(tier1, 'totally-unknown', global_pricing=tier2)
    assert matched is False
    assert p_in is None and p_out is None


def test_build_client_same_name_priority_and_hook_zero_vs_null(session_factory, monkeypatch):
    monkeypatch.setenv('STRICT_INNER_MODEL_ONLY', 'false')

    # 同名大小写不敏感：优先 flagship，若 flagship 为空则复用 flash
    c_flag = build_client_from_user_config(
        base_url='http://10.0.2.81:3000/v1',
        api_key='sk-test',
        model_flash='MyModel',
        model_flagship='mymodel',
        flash_prompt_price_per_m='2',
        flash_completion_price_per_m='4',
        flagship_prompt_price_per_m='10',
        flagship_completion_price_per_m='20',
    )
    assert c_flag.pricing['mymodel']['prompt'] == format(Decimal('0.01'), 'f')
    assert c_flag.pricing['mymodel']['completion'] == format(Decimal('0.02'), 'f')
    assert 'MyModel' not in c_flag.pricing

    c_reuse = build_client_from_user_config(
        base_url='http://10.0.2.81:3000/v1',
        api_key='sk-test',
        model_flash='MyModel',
        model_flagship='mymodel',
        flash_prompt_price_per_m='2',
        flash_completion_price_per_m='4',
    )
    assert c_reuse.pricing['MyModel']['prompt'] == format(Decimal('0.002'), 'f')
    assert c_reuse.pricing['MyModel']['completion'] == format(Decimal('0.004'), 'f')

    # 写入全局单价：Free-Compute=0/0，Flagship-DB=10/20（元/百万）
    with session_factory() as s:
        s.add_all([
            ModelPricingConfig(
                model_name='Free-Compute',
                model_name_cf='free-compute',
                prompt_price_per_m=Decimal('0'),
                completion_price_per_m=Decimal('0'),
                currency='CNY',
                updated_by='admin',
            ),
            ModelPricingConfig(
                model_name='Flagship-DB',
                model_name_cf='flagship-db',
                prompt_price_per_m=Decimal('10'),
                completion_price_per_m=Decimal('20'),
                currency='CNY',
                updated_by='admin',
            ),
        ])
        s.commit()

    # 用户只填 flash 单价（5/10），flagship 留空应自动回落全局表（10/20）
    client_mix = build_client_from_user_config(
        base_url='http://10.0.2.81:3000/v1',
        api_key='sk-test',
        model_flash='Flash-Personal',
        model_flagship='Flagship-DB',
        flash_prompt_price_per_m='5',
        flash_completion_price_per_m='10',
    )
    client_mix.use_openai = True
    client_mix.client = _make_fake_openai_client('ok', prompt_tokens=1_000_000, completion_tokens=500_000)
    with session_factory() as s:
        assert attach_llm_usage_hook(client_mix, s, tenant_id=1, user_id=1, module='qa', target_id='P1') is True
    client_mix.chat([{'role': 'user', 'content': 'hi'}], model_tier='flash')
    client_mix.chat([{'role': 'user', 'content': 'hi'}], model_tier='flagship')

    # Free-Compute=0/0 -> pricing_matched=True, estimated_cost=0.000000
    client_free = LLMClient(
        {'base_url': 'http://10.0.2.81:3000/v1', 'models': {'flash': 'Free-Compute', 'flagship': 'No-Price-At-All'}, 'pricing': {}},
        'sk-test',
    )
    client_free.use_openai = True
    client_free.client = _make_fake_openai_client('ok', prompt_tokens=2000, completion_tokens=1000)
    with session_factory() as s:
        attach_llm_usage_hook(client_free, s, tenant_id=1, user_id=1, module='qa', target_id='P2')
    client_free.chat([{'role': 'user', 'content': 'hi'}], model_tier='flash')
    client_free.chat([{'role': 'user', 'content': 'hi'}], model_tier='flagship')

    # record_usage_fallback 自动应用 Tier 2 全局表
    with session_factory() as s:
        assert record_usage_fallback(
            s,
            {'prompt_tokens': 1_000_000, 'completion_tokens': 0, 'model': 'flagship-db'},
            tenant_id=1,
            user_id=1,
            module='interpretation',
            target_id='P3',
        ) is True

    with session_factory() as s:
        logs = s.query(LlmUsageLog).order_by(LlmUsageLog.id.asc()).all()
        assert len(logs) == 5
        # Flash-Personal: 1M * 5 + 0.5M * 10 = 10
        assert logs[0].pricing_matched is True and logs[0].estimated_cost == Decimal('10.000000')
        # Flagship-DB (fallback to Tier 2): 1M * 10 + 0.5M * 20 = 20
        assert logs[1].pricing_matched is True and logs[1].estimated_cost == Decimal('20.000000')
        # Free-Compute (0/0): matched=True, cost=0.000000
        assert logs[2].pricing_matched is True and logs[2].estimated_cost == Decimal('0.000000')
        # No-Price-At-All: matched=False, cost=None
        assert logs[3].pricing_matched is False and logs[3].estimated_cost is None
        # Fallback Flagship-DB: 1M * 10 = 10
        assert logs[4].pricing_matched is True and logs[4].estimated_cost == Decimal('10.000000')


def test_personal_model_config_price_crud_validation_and_passthrough(
    client, session_factory, admin_token, auth_headers, monkeypatch
):
    monkeypatch.setenv('STRICT_INNER_MODEL_ONLY', 'false')

    # 1) 成对校验 / 负数 / NaN / Inf / bool 拦截
    for bad_prices in (
        {'flash_prompt_price_per_m': '5', 'flash_completion_price_per_m': None},
        {'flagship_prompt_price_per_m': None, 'flagship_completion_price_per_m': '10'},
        {'flash_prompt_price_per_m': '-1', 'flash_completion_price_per_m': '2'},
        {'flash_prompt_price_per_m': 'NaN', 'flash_completion_price_per_m': '2'},
        {'flash_prompt_price_per_m': 'Inf', 'flash_completion_price_per_m': '2'},
        {'flash_prompt_price_per_m': True, 'flash_completion_price_per_m': '2'},
    ):
        resp = client.put(
            '/api/model-config/my',
            headers=auth_headers(admin_token),
            json={
                'provider_name': '测试网关',
                'base_url': 'http://10.0.2.81:3000/v1',
                'api_key': 'sk-test-secret-1234',
                'model_flash': 'Custom-Flash',
                'model_flagship': 'Custom-Flagship',
                'supports_reasoning_effort': False,
                'enabled': True,
                **bad_prices,
            },
        )
        assert resp.status_code == 422, f'预期 422，实际 {resp.status_code}: {bad_prices}'

    # 2) 保存合法单价（含 100 无科学计数法、0 免费算力）并回显
    save_resp = client.put(
        '/api/model-config/my',
        headers=auth_headers(admin_token),
        json={
            'provider_name': '测试网关',
            'base_url': 'http://10.0.2.81:3000/v1',
            'api_key': 'sk-test-secret-1234',
            'model_flash': 'Custom-Flash',
            'model_flagship': 'Custom-Flagship',
            'supports_reasoning_effort': False,
            'enabled': True,
            'flash_prompt_price_per_m': '0',
            'flash_completion_price_per_m': '0',
            'flagship_prompt_price_per_m': '100',
            'flagship_completion_price_per_m': '200.50',
        },
    )
    assert save_resp.status_code == 200
    saved = save_resp.json()
    assert saved['flash_prompt_price_per_m'] == '0'
    assert saved['flash_completion_price_per_m'] == '0'
    assert saved['flagship_prompt_price_per_m'] == '100'
    assert saved['flagship_completion_price_per_m'] == '200.5'

    get_resp = client.get('/api/model-config/my', headers=auth_headers(admin_token))
    assert get_resp.status_code == 200
    assert get_resp.json()['flagship_prompt_price_per_m'] == '100'

    # 3) 验证 user_llm._load_client_for_user 透传 4 项单价与全局表
    captured: dict = {}
    orig_builder = gw_mod.build_client_from_user_config

    def _spy_builder(**kwargs):
        captured.update(kwargs)
        return orig_builder(**kwargs)

    monkeypatch.setattr(gw_mod, 'build_client_from_user_config', _spy_builder)
    with session_factory() as s:
        s.add(ModelPricingConfig(
            model_name='Global-X',
            model_name_cf='global-x',
            prompt_price_per_m=Decimal('12'),
            completion_price_per_m=Decimal('24'),
            currency='CNY',
            updated_by='admin',
        ))
        s.commit()
        admin_user = s.query(User).filter_by(username='admin').first()
        assert admin_user is not None
        admin_uid = admin_user.id
    built = user_llm_mod._load_client_for_user(session_factory, user_id=admin_uid)
    assert built is not None
    assert captured['flash_prompt_price_per_m'] == Decimal('0.000000')
    assert captured['flagship_prompt_price_per_m'] == Decimal('100.000000')
    assert 'Global-X' in (captured.get('global_pricing') or {})

    # 4) /test 接口接受单价参数（半对 422）且不写 llm_usage_logs
    test_bad = client.post(
        '/api/model-config/test',
        headers=auth_headers(admin_token),
        json={
            'base_url': 'http://10.0.2.81:3000/v1',
            'api_key': 'sk-test-secret-1234',
            'model_flash': 'Custom-Flash',
            'flash_prompt_price_per_m': '3',
        },
    )
    assert test_bad.status_code == 422
    with session_factory() as s:
        assert s.query(LlmUsageLog).count() == 0

    # 5) 置空清除已保存的单价
    clear_resp = client.put(
        '/api/model-config/my',
        headers=auth_headers(admin_token),
        json={
            'provider_name': '测试网关',
            'base_url': 'http://10.0.2.81:3000/v1',
            'model_flash': 'Custom-Flash',
            'model_flagship': 'Custom-Flagship',
            'supports_reasoning_effort': False,
            'enabled': True,
            'flash_prompt_price_per_m': None,
            'flash_completion_price_per_m': None,
            'flagship_prompt_price_per_m': None,
            'flagship_completion_price_per_m': None,
        },
    )
    assert clear_resp.status_code == 200
    cleared = clear_resp.json()
    assert cleared['flash_prompt_price_per_m'] is None
    assert cleared['flagship_completion_price_per_m'] is None


def test_platform_pricing_crud_auth_audit_slash_and_backfill(
    client, session_factory, admin_token, reader_token, reviewer_token, auth_headers
):
    # 1) 未登录 401 / 非管理员 403
    assert client.get('/api/platform/llm-usage/pricing').status_code == 401
    assert client.put('/api/platform/llm-usage/pricing', json={'model_name': 'M', 'prompt_price_per_m': 1, 'completion_price_per_m': 2}).status_code == 401
    assert client.delete('/api/platform/llm-usage/pricing/M').status_code == 401

    for tok in (reader_token, reviewer_token):
        assert client.get('/api/platform/llm-usage/pricing', headers=auth_headers(tok)).status_code == 403
        assert client.put(
            '/api/platform/llm-usage/pricing',
            headers=auth_headers(tok),
            json={'model_name': 'M', 'prompt_price_per_m': 1, 'completion_price_per_m': 2},
        ).status_code == 403
        assert client.delete('/api/platform/llm-usage/pricing/M', headers=auth_headers(tok)).status_code == 403

    # 2) 种子 5 条用量流水测试安全回补边界
    with session_factory() as s:
        s.add_all([
            # A: 目标模型，未定价 -> 必须回补
            LlmUsageLog(
                tenant_id=1, module='qa', model_name='Pro/Qwen/Qwen3-32B',
                prompt_tokens=1_000_000, completion_tokens=500_000, total_tokens=1_500_000,
                estimated_cost=None, currency='CNY', pricing_matched=False,
            ),
            # B: 同模型不同大小写，未定价 -> 必须回补
            LlmUsageLog(
                tenant_id=1, module='interpretation', model_name='pro/qwen/qwen3-32b',
                prompt_tokens=500_000, completion_tokens=0, total_tokens=500_000,
                estimated_cost=None, currency='CNY', pricing_matched=False,
            ),
            # C: 同模型，但已定价（如个人自定义价） -> 绝不能篡改
            LlmUsageLog(
                tenant_id=1, module='qa', model_name='Pro/Qwen/Qwen3-32B',
                prompt_tokens=100_000, completion_tokens=100_000, total_tokens=200_000,
                estimated_cost=Decimal('9.999999'), currency='CNY', pricing_matched=True,
            ),
            # D: 同模型，pricing_matched=False 但 estimated_cost 非空 -> 绝不能篡改
            LlmUsageLog(
                tenant_id=1, module='qa', model_name='Pro/Qwen/Qwen3-32B',
                prompt_tokens=100_000, completion_tokens=0, total_tokens=100_000,
                estimated_cost=Decimal('1.234567'), currency='CNY', pricing_matched=False,
            ),
            # E: 其他模型，未定价 -> 绝不能篡改
            LlmUsageLog(
                tenant_id=1, module='qa', model_name='Unpriced-Other',
                prompt_tokens=100_000, completion_tokens=0, total_tokens=100_000,
                estimated_cost=None, currency='CNY', pricing_matched=False,
            ),
            # F: 仅有个人价（无全局/yaml）-> summary 标 personal_or_mixed
            LlmUsageLog(
                tenant_id=1, module='qa', model_name='Personal-Only-Model',
                prompt_tokens=100_000, completion_tokens=0, total_tokens=100_000,
                estimated_cost=Decimal('0.500000'), currency='CNY', pricing_matched=True,
            ),
            # G: 免费模型未定价，随后用 0/0 回补
            LlmUsageLog(
                tenant_id=1, module='qa', model_name='Free-Local-LLM',
                prompt_tokens=2000, completion_tokens=1000, total_tokens=3000,
                estimated_cost=None, currency='CNY', pricing_matched=False,
            ),
        ])
        s.commit()

    # 先关闭 backfill_unpriced=False 保存，不应修改历史流水
    r_no_bf = client.put(
        '/api/platform/llm-usage/pricing',
        headers=auth_headers(admin_token),
        json={
            'model_name': 'Pro/Qwen/Qwen3-32B',
            'prompt_price_per_m': '2',
            'completion_price_per_m': '6',
            'backfill_unpriced': False,
        },
    )
    assert r_no_bf.status_code == 200
    assert r_no_bf.json()['backfilled_count'] == 0

    # 再开启 backfill_unpriced=True 更新（大小写不同仍合并同一行）
    r_bf = client.put(
        '/api/platform/llm-usage/pricing',
        headers=auth_headers(admin_token),
        json={
            'model_name': 'Pro/Qwen/Qwen3-32B',
            'prompt_price_per_m': '4',
            'completion_price_per_m': '10',
            'backfill_unpriced': True,
        },
    )
    assert r_bf.status_code == 200
    assert r_bf.json()['backfilled_count'] == 2
    assert r_bf.json()['item']['prompt_price_per_m'] == '4'
    assert r_bf.json()['item']['completion_price_per_m'] == '10'

    # 免费算力 0/0 回补
    r_free = client.put(
        '/api/platform/llm-usage/pricing',
        headers=auth_headers(admin_token),
        json={
            'model_name': 'Free-Local-LLM',
            'prompt_price_per_m': 0,
            'completion_price_per_m': 0,
            'backfill_unpriced': True,
        },
    )
    assert r_free.status_code == 200
    assert r_free.json()['backfilled_count'] == 1

    with session_factory() as s:
        logs = s.query(LlmUsageLog).order_by(LlmUsageLog.id.asc()).all()
        # A: 1M*4 + 0.5M*10 = 9.000000
        assert logs[0].pricing_matched is True and logs[0].estimated_cost == Decimal('9.000000')
        # B: 0.5M*4 = 2.000000
        assert logs[1].pricing_matched is True and logs[1].estimated_cost == Decimal('2.000000')
        # C/D/E 原封不动
        assert logs[2].pricing_matched is True and logs[2].estimated_cost == Decimal('9.999999')
        assert logs[3].pricing_matched is False and logs[3].estimated_cost == Decimal('1.234567')
        assert logs[4].pricing_matched is False and logs[4].estimated_cost is None
        # G: 0/0 免费算力
        assert logs[6].pricing_matched is True and logs[6].estimated_cost == Decimal('0.000000')

        # 审计日志落库
        upsert_audits = s.query(AuditLog).filter_by(action='llm_pricing_upsert').all()
        assert len(upsert_audits) == 3
        assert json.loads(upsert_audits[1].detail)['backfilled_count'] == 2

    # 3) GET pricing & summary 字段融合验证
    list_resp = client.get('/api/platform/llm-usage/pricing', headers=auth_headers(admin_token))
    assert list_resp.status_code == 200
    list_data = list_resp.json()
    assert list_data['unit'] == '元 / 百万 Tokens'
    names = {it['model_name']: it for it in list_data['items']}
    assert names['Pro/Qwen/Qwen3-32B']['source'] == 'custom'
    assert names['Pro/Qwen/Qwen3-32B']['has_custom_override'] is True
    assert names['DeepSeek-V4.1-Flash-1017']['source'] == 'yaml_default'

    sum_resp = client.get('/api/platform/llm-usage/summary?days=0&scope=all', headers=auth_headers(admin_token))
    assert sum_resp.status_code == 200
    by_model = {m['model_name']: m for m in sum_resp.json()['by_model']}
    assert by_model['Pro/Qwen/Qwen3-32B']['price_source'] == 'custom'
    assert by_model['Pro/Qwen/Qwen3-32B']['has_global_override'] is True
    assert by_model['Pro/Qwen/Qwen3-32B']['unit_prompt_price_per_m'] == '4'
    assert by_model['Pro/Qwen/Qwen3-32B']['unit_prompt_price'] == '0.004'
    assert by_model['Personal-Only-Model']['price_source'] == 'personal_or_mixed'
    assert by_model['Unpriced-Other']['price_source'] == 'unconfigured'
    assert by_model['Free-Local-LLM']['unit_prompt_price_per_m'] == '0'

    # 4) 含 '/' 模型名 DELETE 成功、重复 DELETE 404、覆盖 YAML 默认模型后恢复默认
    del_resp = client.delete(
        '/api/platform/llm-usage/pricing/Pro/Qwen/Qwen3-32B',
        headers=auth_headers(admin_token),
    )
    assert del_resp.status_code == 200
    assert del_resp.json()['reverted_to_yaml_default'] is False

    del_again = client.delete(
        '/api/platform/llm-usage/pricing/Pro/Qwen/Qwen3-32B',
        headers=auth_headers(admin_token),
    )
    assert del_again.status_code == 404

    client.put(
        '/api/platform/llm-usage/pricing',
        headers=auth_headers(admin_token),
        json={
            'model_name': 'DeepSeek-V4.1-Flash-1017',
            'prompt_price_per_m': '99',
            'completion_price_per_m': '199',
        },
    )
    rev_resp = client.delete(
        '/api/platform/llm-usage/pricing/DeepSeek-V4.1-Flash-1017',
        headers=auth_headers(admin_token),
    )
    assert rev_resp.status_code == 200
    assert rev_resp.json()['reverted_to_yaml_default'] is True
    assert rev_resp.json()['fallback_prompt_price_per_m'] is not None

    with session_factory() as s:
        assert s.query(AuditLog).filter_by(action='llm_pricing_delete').count() == 2

    # 5) 负数/bool/空串校验
    for payload in (
        {'model_name': 'Bad', 'prompt_price_per_m': -1, 'completion_price_per_m': 2},
        {'model_name': 'Bad', 'prompt_price_per_m': True, 'completion_price_per_m': 2},
        {'model_name': 'Bad', 'prompt_price_per_m': 'NaN', 'completion_price_per_m': 2},
        {'model_name': '   ', 'prompt_price_per_m': 1, 'completion_price_per_m': 2},
    ):
        bad_r = client.put('/api/platform/llm-usage/pricing', headers=auth_headers(admin_token), json=payload)
        assert bad_r.status_code == 422


def test_sqlite_migration_idempotent_and_frontend_markers(tmp_path):
    db_file = tmp_path / 'legacy_c9_10.db'
    eng = create_engine(f'sqlite:///{db_file}')
    with eng.begin() as conn:
        conn.execute(text(
            'CREATE TABLE user_model_configs ('
            'id INTEGER PRIMARY KEY AUTOINCREMENT, '
            'user_id INTEGER NOT NULL, '
            'provider_name VARCHAR(64) NOT NULL, '
            'base_url VARCHAR(256) NOT NULL, '
            'api_key_cipher TEXT NOT NULL, '
            'model_flash VARCHAR(128) NOT NULL, '
            'model_flagship VARCHAR(128), '
            'supports_reasoning_effort BOOLEAN DEFAULT 0, '
            'enabled BOOLEAN DEFAULT 1, '
            'created_at DATETIME, '
            'updated_at DATETIME)'
        ))
        conn.execute(text(
            "INSERT INTO user_model_configs (user_id, provider_name, base_url, api_key_cipher, model_flash) "
            "VALUES (1, 'old', 'http://10.0.2.81:3000/v1', 'cipher', 'old-model')"
        ))

    res1 = migrate_c9_10(engine=eng)
    res2 = migrate_c9_10(engine=eng)
    assert res1 and res2

    insp = inspect(eng)
    umc_cols = {c['name'] for c in insp.get_columns('user_model_configs')}
    for col in (
        'flash_prompt_price_per_m',
        'flash_completion_price_per_m',
        'flagship_prompt_price_per_m',
        'flagship_completion_price_per_m',
    ):
        assert col in umc_cols
    assert 'model_pricing_configs' in set(insp.get_table_names())
    with eng.connect() as conn:
        cnt = conn.execute(text('SELECT COUNT(*) FROM user_model_configs')).scalar()
        assert cnt == 1
    eng.dispose()

    # 前端源码标记校验（仅当挂载了 frontend/src 时检查）
    panel_path = ROOT / 'frontend/src/components/UsageCostPanel.vue'
    if panel_path.is_file():
        panel_txt = panel_path.read_text(encoding='utf-8')
        for marker in ('元 / 百万 Tokens', '新增模型单价', '配置单价', '同步回补历史未定价记录', '恢复默认'):
            assert marker in panel_txt

        form_txt = (ROOT / 'frontend/src/components/ModelConfigForm.vue').read_text(encoding='utf-8')
        assert '元 / 百万 Tokens' in form_txt
        assert '留空' in form_txt

        api_txt = (ROOT / 'frontend/src/api/index.ts').read_text(encoding='utf-8')
        assert "split('/').map(encodeURIComponent).join('/')" in api_txt
