# -*- coding: utf-8 -*-
"""C9.5 · 侧栏固定、三套主题重构与全链路 Decimal Token 成本统计测试（全离线）。"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, inspect

from backend.models import (
    AuditLog,
    Enterprise,
    EnterpriseProfile,
    Industry,
    LlmUsageLog,
    Policy,
    PolicyClause,
    PolicyFile,
    Region,
    Tenant,
)
from backend.services.enterprise import EnterpriseServiceError, smart_intake
from backend.services.interpretation import generate_interpretation
from backend.services.qa import ask_policy_qa
from core.interfaces import LLMResponse
from core.llm_gateway import LLMClient, get_effective_pricing_catalog
from core.text_normalize import sha256_text
from scripts.init_prod import run_init_prod
from scripts.migrate_c9_5_llm_usage import migrate as migrate_c9_5

ROOT = Path(__file__).resolve().parents[1]


def _make_fake_openai_client(content: str, prompt_tokens=None, completion_tokens=None, *, omit_usage: bool = False):
    usage = None if omit_usage else SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )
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


def test_gateway_decimal_pricing_unpriced_and_usage_hook():
    catalog = get_effective_pricing_catalog()
    assert catalog['currency'] == 'CNY'
    assert 'DeepSeek-V4.1-Flash-1017' in catalog['models']

    env_cfg = {
        'base_url': 'http://10.0.2.81:3000/v1',
        'models': {'flagship': 'DeepSeek-V4.1-Flash-1017', 'flash': 'unknown-unpriced-model'},
        'pricing': {
            'currency': 'CNY',
            'DeepSeek-V4.1-Flash-1017': {'prompt': 0.002, 'completion': 0.008},
        },
        'chat_options': {},
    }
    client = LLMClient(env_cfg, 'sk-test-only')
    # 大小写不敏感匹配：将 models.flagship 改成小写验证匹配
    client.models['flagship'] = 'deepseek-v4.1-flash-1017'
    client.client = _make_fake_openai_client('{"ok": true}', prompt_tokens=1500, completion_tokens=500)
    client.use_openai = True

    events: list[dict] = []
    client.set_usage_hook(events.append)

    resp1 = client.chat([{'role': 'user', 'content': 'hello'}], model_tier='flagship')
    assert resp1.prompt_tokens == 1500
    assert resp1.completion_tokens == 500
    # 1500*0.002/1000 + 500*0.008/1000 = 0.003 + 0.004 = 0.007000
    assert len(events) == 1
    assert events[0]['pricing_matched'] is True
    assert events[0]['estimated_cost'] == '0.007000'
    assert events[0]['usage_estimated'] is False

    # 未配置单价模型：必须返回 None（绝不虚报 0），且统计 unpriced_calls
    client.client = _make_fake_openai_client('{"ok": true}', prompt_tokens=400, completion_tokens=100)
    client.chat([{'role': 'user', 'content': 'hi'}], model_tier='flash')
    assert len(events) == 2
    assert events[1]['pricing_matched'] is False
    assert events[1]['estimated_cost'] is None

    # 上游 usage 缺失时走安全字符估算，标记 usage_estimated=True，且 hook 抛异常不阻断
    def _boom_hook(ev: dict):
        events.append(ev)
        raise RuntimeError('hook fail')

    client.set_usage_hook(_boom_hook)
    client.client = _make_fake_openai_client('回复内容测试', omit_usage=True)
    resp3 = client.chat([{'role': 'user', 'content': '测试文本长度'}], model_tier='flagship')
    assert resp3.prompt_tokens >= 1
    assert events[-1]['usage_estimated'] is True

    snap = client.total_usage()
    assert snap['calls'] == 3
    assert snap['priced_calls'] == 2
    assert snap['unpriced_calls'] == 1
    assert snap['total_tokens'] == snap['prompt_tokens'] + snap['completion_tokens']
    assert snap['cost_decimal'].startswith('0.007')


def test_migrate_c9_5_and_init_prod_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv('SEED_DEMO_DATA', '0')
    monkeypatch.setenv('POLICYGUARD_ADMIN_PASSWORD', 'AdminInitPass9!')
    monkeypatch.setenv('POLICYGUARD_REVIEWER_PASSWORD', 'ReviewInitPass9!')
    monkeypatch.setenv('POLICYGUARD_READER_PASSWORD', 'ReaderInitPass9!')
    db_url = f"sqlite:///{(tmp_path / 'c95_mig.db').as_posix()}"
    eng = create_engine(db_url)

    first_init = run_init_prod(engine=eng, database_url=db_url, skip_import=True)
    assert first_init['ok'] is True
    assert 'c9_5_llm_usage' in first_init['migrations']
    assert 'llm_usage_logs' in set(inspect(eng).get_table_names())

    rep1 = migrate_c9_5(engine=eng)
    assert rep1['llm_usage_logs_table_created'] is False
    second_init = run_init_prod(engine=eng, database_url=db_url, skip_import=True)
    assert second_init['migrations']['c9_5_llm_usage']['llm_usage_logs_table_created'] is False
    eng.dispose()


def _seed_policy_and_enterprise(session, tenant_id: int) -> tuple[str, str, int]:
    now = datetime.now()
    full_pid = 'POL-C95-FULL'
    link_pid = 'POL-C95-LINK'

    if session.get(Region, '110000') is None:
        session.add(Region(region_code='110000', region_name='北京市', level='provincial'))
    if session.get(Industry, 'I65') is None:
        session.add(Industry(industry_code='I65', industry_name='软件和信息技术服务业', is_selectable=True))
    session.flush()

    ent = Enterprise(
        tenant_id=tenant_id,
        name='测试智安科技有限公司',
        region_code='110000',
        industry_code='I65',
        profile_status='confirmed',
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    session.add(ent)
    session.flush()
    prof = EnterpriseProfile(
        tenant_id=tenant_id,
        enterprise_id=ent.id,
        region_code='110000',
        industry_code='I65',
        scale='中小企业',
        policy_types=['资质认定'],
        qualifications=['高新技术企业'],
        keywords=['网络安全'],
        confirmed_at=now,
        updated_at=now,
    )
    session.add(prof)

    clause_text = '在北京市注册的软件和信息技术服务业企业可申请高新技术企业认定，补助资金最高200万元。'
    ext_sha = sha256_text(clause_text)
    p_full = Policy(
        policy_id=full_pid,
        title='北京市软件和网络安全支持政策（测试）',
        issuer='北京市科委',
        document_no='京科发〔2027〕1号',
        policy_type='资质认定',
        region_code='110000',
        region_name='北京市',
        status='active',
        content_status='full_text',
        auto_interpretation_enabled=True,
        raw_text=clause_text,
        raw_text_available=True,
        raw_text_sha256=ext_sha,
        source_url='https://kw.beijing.gov.cn/test',
    )
    p_link = Policy(
        policy_id=link_pid,
        title='仅外链政策测试',
        status='active',
        content_status='link_only',
        body_status_label='正文待补充（仅外链）',
        auto_interpretation_enabled=False,
        raw_text=None,
        raw_text_available=False,
        source_url='https://kw.beijing.gov.cn/linkonly',
    )
    session.add_all([p_full, p_link])
    session.flush()
    f_full = PolicyFile(
        file_id='FILE-C95-1',
        policy_id=full_pid,
        role='main',
        sha256=ext_sha,
        extracted_sha256=ext_sha,
        extracted_text=clause_text,
        source_url='https://kw.beijing.gov.cn/test',
    )
    c_full = PolicyClause(
        clause_id='CL-C95-1',
        policy_id=full_pid,
        file_id='FILE-C95-1',
        seq=1,
        clause_no='第一条',
        char_start=0,
        char_end=len(clause_text),
        text=clause_text,
        source_sha256=ext_sha,
    )
    session.add(f_full)
    session.flush()
    session.add(c_full)
    session.commit()
    return full_pid, link_pid, ent.id


def test_three_business_chains_usage_and_zero_token_gates(client, session_factory, admin_token, reader_token, auth_headers, monkeypatch):
    with session_factory() as s:
        full_pid, link_pid, _ent_id = _seed_policy_and_enterprise(s, tenant_id=1)

    env_cfg = {
        'base_url': 'http://10.0.2.81:3000/v1',
        'models': {'flagship': 'DeepSeek-V4.1-Flash-1017', 'flash': 'DeepSeek-V4.1-Flash-1017'},
        'pricing': {
            'currency': 'CNY',
            'DeepSeek-V4.1-Flash-1017': {'prompt': 0.002, 'completion': 0.008},
        },
        'chat_options': {},
    }
    actor = {'sub': 'admin', 'role': 'admin', 'uid': 1, 'tenant_id': 1}

    # 1) 0-Token 拦截路径绝不写 llm_usage_logs：link_only 解读 + 资格类拒答 + 字典建档 + 模型探针
    monkeypatch.delenv('PRIVATE_API_KEY', raising=False)
    with session_factory() as s:
        try:
            generate_interpretation(s, 1, link_pid, actor=actor)
        except Exception:
            pass
        s.rollback()
    with session_factory() as s:
        with pytest.raises(EnterpriseServiceError) as exc_q1:
            ask_policy_qa(s, 1, '双湃智安符合高新技术企业认定吗？', policy_id=full_pid, actor=actor)
        assert exc_q1.value.status_code == 503
        s.rollback()
    with session_factory() as s:
        with pytest.raises(EnterpriseServiceError) as exc_q2:
            ask_policy_qa(s, 1, '完全不存在于原文中的火星飞船补贴是多少', policy_id=full_pid, actor=actor)
        assert exc_q2.value.status_code == 503
        s.rollback()
    with session_factory() as s:
        smart_intake(s, 1, '北京双湃智安科技有限公司', actor=actor)
        s.commit()
    with session_factory() as s:
        smart_intake(s, 1, '某无密钥新企业', intro='位于北京市朝阳区软件企业', gateway=None, actor=actor)
        s.commit()

    # 连接探针不计入业务账单
    probe_resp = client.post(
        '/api/model-config/test',
        headers=auth_headers(admin_token),
        json={
            'base_url': 'http://127.0.0.1:1/v1',
            'api_key': 'sk-probe',
            'model_flash': 'DeepSeek-V4.1-Flash-1017',
        },
    )
    assert probe_resp.status_code in (200, 400, 422)

    with session_factory() as s:
        assert s.query(LlmUsageLog).count() == 0

    # 2) 三条真实 LLM 链路正常记账且零 prompt/企业明文落库
    clause_quote = '在北京市注册的软件和信息技术服务业企业可申请高新技术企业认定，补助资金最高200万元。'
    interp_json = json.dumps({
        'sections': [
            {'section': sec, 'content': f'{sec}说明：最高200万元。', 'citations': [
                {'clause_id': 'CL-C95-1', 'char_start': 0, 'char_end': len(clause_quote), 'quote': clause_quote}
            ]}
            for sec in ('核心定位与支持方向', '基本申报门槛', '支持额度与方式', '申报时限与受理部门', '核心材料与注意事项')
        ]
    }, ensure_ascii=False)
    gw_interp = LLMClient(env_cfg, 'sk-test')
    gw_interp.use_openai = True
    gw_interp.client = _make_fake_openai_client(interp_json, prompt_tokens=1000, completion_tokens=500)

    qa_json = json.dumps({
        'answer': '补助资金最高200万元。',
        'citations': [{'clause_id': 'CL-C95-1', 'char_start': 0, 'char_end': len(clause_quote), 'quote': clause_quote}],
    }, ensure_ascii=False)
    gw_qa = LLMClient(env_cfg, 'sk-test')
    gw_qa.use_openai = True
    gw_qa.client = _make_fake_openai_client(qa_json, prompt_tokens=800, completion_tokens=200)

    intake_json = json.dumps({
        'region_code': '110000',
        'industry_code': 'I65',
        'scale': '中小企业',
        'policy_types': ['资质认定'],
        'keywords': ['网络安全'],
        'qualifications': [],
        'attribute_status': {},
    }, ensure_ascii=False)
    gw_intake = LLMClient(env_cfg, 'sk-test')
    gw_intake.use_openai = True
    gw_intake.client = _make_fake_openai_client(intake_json, prompt_tokens=500, completion_tokens=250)

    with session_factory() as s:
        generate_interpretation(s, 1, full_pid, actor=actor, llm_client=gw_interp)
        s.commit()
    with session_factory() as s:
        ask_policy_qa(s, 1, '补助资金最高多少万元？', policy_id=full_pid, actor=actor, llm_client=gw_qa)
        s.commit()
    with session_factory() as s:
        smart_intake(
            s,
            1,
            '保密测试企业甲',
            intro='公司联系人张三 13800138000 主营网络安全软件',
            gateway=gw_intake,
            actor=actor,
        )
        s.commit()

    with session_factory() as s:
        rows = s.query(LlmUsageLog).order_by(LlmUsageLog.id.asc()).all()
        assert len(rows) == 3
        assert [r.module for r in rows] == ['interpretation', 'qa', 'enterprise_intake']
        assert rows[0].target_id == full_pid
        assert rows[1].target_id == full_pid
        assert rows[2].target_id is None
        assert all(r.user_id == 1 for r in rows)
        # 绝不存明文提问/企业敏感词
        serialized = ' '.join(str(r.target_id or '') + str(r.model_name or '') for r in rows)
        assert '保密测试企业甲' not in serialized
        assert '13800138000' not in serialized

    # 3) 管理员接口鉴权与聚合汇总/分页/导出验证
    assert client.get('/api/platform/llm-usage/summary').status_code == 401
    assert client.get('/api/platform/llm-usage/summary', headers=auth_headers(reader_token)).status_code == 403
    assert client.get('/api/platform/llm-usage/logs', headers=auth_headers(reader_token)).status_code == 403
    assert client.get('/api/platform/llm-usage/export', headers=auth_headers(reader_token)).status_code == 403

    r_sum = client.get('/api/platform/llm-usage/summary', headers=auth_headers(admin_token))
    assert r_sum.status_code == 200
    body = r_sum.json()
    assert body['scope'] == 'all'
    assert body['total_calls'] == 3
    assert body['prompt_tokens'] == 2300
    assert body['completion_tokens'] == 950
    assert body['total_tokens'] == 3250
    # 0.006 + 0.0032 + 0.003 = 0.0122 -> 0.01 / 0.0122
    assert body['estimated_cost'] == '0.01'
    assert body['estimated_cost_exact'] == '0.0122'
    assert len(body['by_module']) == 3
    assert len(body['by_tenant']) == 1

    r_logs = client.get('/api/platform/llm-usage/logs?page=1&page_size=2', headers=auth_headers(admin_token))
    assert r_logs.status_code == 200
    assert r_logs.json()['total'] == 3
    assert len(r_logs.json()['items']) == 2

    r_csv = client.get('/api/platform/llm-usage/export', headers=auth_headers(admin_token))
    assert r_csv.status_code == 200
    assert r_csv.content.startswith(b'\xef\xbb\xbf')
    csv_txt = r_csv.content.decode('utf-8-sig')
    assert '五段式政策解读' in csv_txt
    assert '企业智能建档' in csv_txt

    with session_factory() as s:
        audit_hit = s.query(AuditLog).filter(AuditLog.action == 'export_llm_usage').first()
        assert audit_hit is not None


def test_frontend_sticky_sidebar_themes_and_code_hygiene():
    app_vue_path = ROOT / 'frontend/src/App.vue'
    if app_vue_path.is_file():
        app_vue = app_vue_path.read_text(encoding='utf-8')
        assert 'position: sticky;' in app_vue
        assert 'top: 58px;' in app_vue
        assert 'height: calc(100vh - 58px);' in app_vue
        assert 'overflow-y: auto;' in app_vue
        assert '.app-aside' not in app_vue
        assert 'header-theme-switcher' in app_vue
        assert 'command="theme-light"' not in app_vue
        assert 'command="theme-slate"' not in app_vue
        assert 'command="theme-navy"' not in app_vue
        assert 'text-color="#cbd5e1"' not in app_vue

        main_css = (ROOT / 'frontend/src/styles/main.css').read_text(encoding='utf-8')
        for token in ('[data-theme="slate"]', '[data-theme="navy"]', '--sb-bg:', '--sb-text:', '--sb-active-bg:', '--el-bg-color:', '--el-text-color-primary:'):
            assert token in main_css
        print_section = main_css.split('@media print', 1)[1]
        assert '--sb-bg:' in print_section
        assert '--header-bg:' in print_section
        assert '--el-bg-color:' in print_section

        branding_ts = (ROOT / 'frontend/src/stores/branding.ts').read_text(encoding='utf-8')
        assert 'BRAND_THEME_OPTIONS' in branding_ts

        admin_usage_view = (ROOT / 'frontend/src/views/AdminUsageView.vue').read_text(encoding='utf-8')
        assert 'UsageCostPanel' in admin_usage_view
        admin_view = (ROOT / 'frontend/src/views/AdminSettingsView.vue').read_text(encoding='utf-8')
        assert "usage: '/admin/usage'" in admin_view

        comp_dts = (ROOT / 'frontend/components.d.ts').read_text(encoding='utf-8')
        assert 'UsageCostPanel' in comp_dts
    else:
        # 容器运行镜像仅包含 frontend/dist，校验证打包 CSS/JS 产物
        css_bundles = list((ROOT / 'frontend/dist/assets').glob('index-*.css'))
        js_bundles = list((ROOT / 'frontend/dist/assets').glob('index-*.js'))
        assert css_bundles and js_bundles
        css_txt = '\n'.join(p.read_text(encoding='utf-8') for p in css_bundles)
        js_txt = '\n'.join(p.read_text(encoding='utf-8') for p in js_bundles)
        assert '--sb-bg:' in css_txt
        assert '--el-bg-color:' in css_txt
        assert 'header-theme-switcher' in css_txt
        assert 'calc(100vh - 58px)' in css_txt
        assert 'header-theme-switcher' in js_txt
        assert '全链路 Token 用量与参考成本统计' in js_txt
        assert 'theme-light' not in js_txt

    for rel in ('backend/services/llm_usage.py', 'scripts/migrate_c9_5_llm_usage.py'):
        txt = (ROOT / rel).read_text(encoding='utf-8')
        assert 'print(' not in txt
        assert 'DEMO_TENANT' not in txt

    for rel in ('.env.example', 'deploy/.env.prod.example', 'docker-compose.yml', 'docker-compose.prod.yml'):
        p = ROOT / rel
        if p.is_file():
            txt = p.read_text(encoding='utf-8')
            assert 'PRIVACY_SANITIZE_ENABLED' in txt
            assert 'PRIVACY_MASK_CONTACT_ENABLED' in txt
            assert 'INNER_MODEL_EXTRA_HOSTS' in txt
