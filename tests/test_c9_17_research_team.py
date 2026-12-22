# -*- coding: utf-8 -*-
"""C9.17 · 高校科研团队双主体视角与科研政策通道接入测试（100% 离线）。"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import io
import json
from pathlib import Path
import re
from urllib.parse import unquote

from docx import Document
import pytest
from sqlalchemy import create_engine, inspect

from backend import models as m
from backend.services import enterprise as ent_svc
from backend.services import matching as match_svc
from backend.services import policy as pol_svc
from backend.services import policy_discovery as disc_svc
from backend.services import qa as qa_svc
from backend.version import APP_VERSION
from core.matching import infer_eligible_subjects, score_pair
from core.policy_react_agent import PolicyToolContext, tool_get_match_breakdown
from core.source_guard import validate_source_url
from scripts.init_prod import run_init_prod
from scripts.migrate_c9_17_research_team import migrate as migrate_c9_17

ROOT = Path(__file__).resolve().parents[1]
AS_OF = date.today()


def _seed_c917_dicts(session) -> None:
    for rc, rn, lv, pc in (
        ('000000', '全国', 'national', None),
        ('110000', '北京市', 'provincial', '000000'),
        ('210000', '辽宁省', 'provincial', '000000'),
        ('210100', '沈阳市', 'municipal', '210000'),
    ):
        session.merge(m.Region(region_code=rc, region_name=rn, level=lv, parent_code=pc))
    session.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', is_selectable=True))
    session.merge(m.Industry(industry_code='M73', industry_name='研究和试验发展', is_selectable=True))


def _sample_research_meta() -> dict:
    return {
        'institution': '北京交通大学工业互联网安全研究中心',
        'leader_name': '陶耀东',
        'leader_title': '教授 / 研究员',
        'research_fields': ['工业互联网安全', '工控安全', '商用密码', '人工智能安全'],
        'academic_roles': ['中国通信学会专委会委员'],
        'prior_projects': ['工信部工业互联网创新发展工程项目'],
        'awards': ['省部级科学技术进步奖'],
        'collab_enterprises': ['北京双湃智安科技有限公司'],
        'secondary_regions': ['210000', '210100'],
    }


def test_c9_17_dual_subject_crud_and_privacy_guard(client, session_factory, admin_token, auth_headers) -> None:
    ah = auth_headers(admin_token)
    with session_factory() as s:
        _seed_c917_dicts(s)
        s.commit()

    # 1. 创建含完整 9 键公开 research_meta（含列表值「商用密码」，不得被误伤）成功
    r_create = client.post(
        '/api/enterprises',
        json={
            'name': '北京交通大学科研团队测试',
            'subject_type': 'research_team',
            'region_code': '110000',
            'industry_code': 'M73',
            'policy_types': ['研发创新', '科研项目'],
            'keywords': ['工业互联网安全', '商用密码'],
            'research_meta': _sample_research_meta(),
        },
        headers=ah,
    )
    assert r_create.status_code == 201, r_create.text
    created = r_create.json()
    assert created['subject_type'] == 'research_team'
    assert created['research_meta']['leader_name'] == '陶耀东'
    assert '商用密码' in created['research_meta']['research_fields']
    assert created['research_meta']['secondary_regions'] == ['210000', '210100']

    # 2. 更新并确认画像（科研团队无需强填 scale，且未传 industry_code 时自动回填 M73）
    r_patch = client.patch(
        f"/api/enterprises/{created['id']}",
        json={
            'research_meta': {
                **_sample_research_meta(),
                'awards': ['省部级科学技术进步奖', '行业学会科技进步一等奖'],
            }
        },
        headers=ah,
    )
    assert r_patch.status_code == 200, r_patch.text
    assert len(r_patch.json()['research_meta']['awards']) == 2

    r_confirm = client.post(
        f"/api/enterprises/{created['id']}/profile/confirm",
        json={
            'subject_type': 'research_team',
            'region_code': '110000',
            'policy_types': ['研发创新', '科研项目'],
            'keywords': ['工业互联网安全', '商用密码'],
            'research_meta': _sample_research_meta(),
        },
        headers=ah,
    )
    assert r_confirm.status_code == 200, r_confirm.text
    conf = r_confirm.json()
    assert conf['profile_status'] == 'confirmed'
    assert conf['industry_code'] == 'M73'
    assert conf['scale'] is None

    # 3. 个人隐私键（phone/mobile/email/birthday/home_address/中文键）与未知键一律 422 拦截
    bad_payloads = [
        {'name': '坏测试1', 'phone': '13800138000'},
        {'name': '坏测试2', 'research_meta': {**_sample_research_meta(), 'mobile': '13800138000'}},
        {'name': '坏测试3', 'research_meta': {**_sample_research_meta(), 'email': 'a@b.edu.cn'}},
        {'name': '坏测试4', 'research_meta': {**_sample_research_meta(), 'birthday': '1980-01-01'}},
        {'name': '坏测试5', 'research_meta': {**_sample_research_meta(), 'home_address': '北京市某小区'}},
        {'name': '坏测试6', 'research_meta': {**_sample_research_meta(), '手机号': '13800138000'}},
        {'name': '坏测试7', 'research_meta': {**_sample_research_meta(), 'unknown_secret_key': 'x'}},
    ]
    for bad in bad_payloads:
        resp = client.post('/api/enterprises', json=bad, headers=ah)
        assert resp.status_code == 422, (bad, resp.status_code, resp.text)


def test_c9_17_migration_idempotent_and_backfill_no_overwrite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('SEED_DEMO_DATA', '0')
    monkeypatch.setenv('POLICYGUARD_ADMIN_PASSWORD', 'AdminInitPass9!')
    monkeypatch.setenv('POLICYGUARD_REVIEWER_PASSWORD', 'ReviewInitPass9!')
    monkeypatch.setenv('POLICYGUARD_READER_PASSWORD', 'ReaderInitPass9!')
    db_url = f"sqlite:///{(tmp_path / 'c917_mig.db').as_posix()}"
    eng = create_engine(db_url)

    r1 = run_init_prod(engine=eng, database_url=db_url, skip_import=True)
    assert r1['ok'] is True
    assert r1['migrations']['c9_17_research_team']['ok'] is True

    insp = inspect(eng)
    assert 'subject_type' in {c['name'] for c in insp.get_columns('enterprises')}
    assert 'research_meta' in {c['name'] for c in insp.get_columns('enterprise_profiles')}
    assert 'eligible_subjects' in {c['name'] for c in insp.get_columns('policies')}

    # 插入一条 eligible_subjects=NULL 政策 + 一条已人工标注政策，验证迁移回填且绝不覆写已标注项
    from backend.database import get_session_factory
    sf = get_session_factory(eng)
    with sf() as s:
        s.merge(m.Policy(
            policy_id='POL-BF-NULL',
            title='北京市高新技术企业认定管理办法',
            issuer='北京市科委',
            status='active',
            content_status='link_only',
            body_status_label='正文待补充（仅外链）',
            auto_interpretation_enabled=False,
            eligible_subjects=None,
        ))
        s.merge(m.Policy(
            policy_id='POL-BF-CUSTOM',
            title='北京市高新技术企业认定专项',
            issuer='北京市科委',
            status='active',
            content_status='link_only',
            body_status_label='正文待补充（仅外链）',
            auto_interpretation_enabled=False,
            eligible_subjects=['consortium'],
        ))
        s.commit()

    m1 = migrate_c9_17(engine=eng)
    assert m1['ok'] is True
    assert m1['policies_backfilled'] == 1
    assert m1['enterprises_subject_type_added'] is False

    m2 = migrate_c9_17(engine=eng)
    assert m2['ok'] is True
    assert m2['policies_backfilled'] == 0

    with sf() as s:
        assert s.get(m.Policy, 'POL-BF-NULL').eligible_subjects == ['enterprise']
        assert s.get(m.Policy, 'POL-BF-CUSTOM').eligible_subjects == ['consortium']

    r2 = run_init_prod(engine=eng, database_url=db_url, skip_import=True)
    assert r2['ok'] is True
    assert r2['migrations']['c9_17_research_team']['policies_backfilled'] == 0
    eng.dispose()


def test_c9_17_demo_research_team_seed_non_preemptive_and_env_toggle(
    session_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with session_factory() as s:
        _seed_c917_dicts(s)
        s.commit()

    # 1. SEED_DEMO_DATA=0 时跳过写入
    monkeypatch.setenv('SEED_DEMO_DATA', '0')
    with session_factory() as s:
        skipped = ent_svc.ensure_demo_research_team(s, tenant_id=1)
        assert skipped['skipped'] is True

    # 2. 先预置「北京双湃智安」并激活 -> 连跑两次 ensure_demo_research_team 幂等 1 行且绝不抢占激活态
    monkeypatch.setenv('SEED_DEMO_DATA', '1')
    with session_factory() as s:
        e_res = ent_svc.ensure_demo_enterprise(s, tenant_id=1)
        assert e_res['is_active'] is True

        rt1 = ent_svc.ensure_demo_research_team(s, tenant_id=1)
        s.commit()
        assert rt1['skipped'] is False
        assert rt1['created'] is True
        assert rt1['is_active'] is False
        assert rt1['name'] == ent_svc.DEMO_RESEARCH_TEAM_NAME

        rt2 = ent_svc.ensure_demo_research_team(s, tenant_id=1)
        s.commit()
        assert rt2['created'] is False
        assert rt2['is_active'] is False

        active_rows = s.query(m.Enterprise).filter_by(tenant_id=1, is_active=True).all()
        assert len(active_rows) == 1
        assert active_rows[0].name == '北京双湃智安'

        rt_rows = s.query(m.Enterprise).filter_by(tenant_id=1, name=ent_svc.DEMO_RESEARCH_TEAM_NAME).all()
        assert len(rt_rows) == 1
        rt_prof = s.query(m.EnterpriseProfile).filter_by(enterprise_id=rt_rows[0].id).first()
        meta_json = json.dumps(rt_prof.research_meta or {}, ensure_ascii=False)
        for priv_key in ('phone', 'mobile', 'email', 'birthday', 'home_address'):
            assert priv_key not in meta_json


def test_c9_17_dual_track_matching_cross_industry_and_snapshot(session_factory) -> None:
    # 1. infer_eligible_subjects 确定性口径
    assert infer_eligible_subjects('2026年北京市高新技术企业认定通知', '北京市科委') == ['enterprise']
    assert 'research_team' in infer_eligible_subjects('国家自然科学基金委员会2026年项目指南', '基金委')
    assert 'consortium' in infer_eligible_subjects('京辽产学研创新联合体联合申报通知', '工信部')
    assert infer_eligible_subjects('关于加强网络安全管理的通用意见', '某部门') == ['enterprise', 'research_team']

    with session_factory() as s:
        _seed_c917_dicts(s)
        policies = [
            # A. 纯企业政策（高企认定）-> 科研团队必须剔除并计入 subject_excluded；企业照常强命中
            m.Policy(
                policy_id='POL-C917-ENT-ONLY',
                title='北京市高新技术企业认定专项扶持办法',
                issuer='北京市科委',
                region_code='110000',
                region_name='北京市',
                policy_type='资质认定',
                status='active',
                deadline=AS_OF + timedelta(days=30),
                raw_text='面向北京市高新技术企业给予专项扶持，支持网络安全软件研发。',
                raw_text_available=True,
                content_status='full_text',
                auto_interpretation_enabled=True,
                eligible_subjects=['enterprise'],
            ),
            # B. 高校科研团队独立牵头政策（国家自然科学基金）
            m.Policy(
                policy_id='POL-C917-RT-LEAD',
                title='国家自然科学基金工业互联网安全重点项目指南',
                issuer='国家自然科学基金委员会',
                region_code='000000',
                region_name='全国',
                policy_type='研发创新',
                status='active',
                deadline=AS_OF + timedelta(days=45),
                raw_text='面向高校与科研院所独立牵头申报，重点资助工业互联网安全与工控安全基础研究。',
                raw_text_available=True,
                content_status='full_text',
                auto_interpretation_enabled=True,
                eligible_subjects=['research_team'],
            ),
            # C. 辽宁协同地区 + 产学研联合申报 + 跨行业 I65（团队为 M73，但 research_fields 命中「工控安全」「工业软件」-> 跨行业防误杀放行！）
            m.Policy(
                policy_id='POL-C917-LN-CONSORTIUM',
                title='辽宁省工业软件与工控安全产学研联合攻关项目通知',
                issuer='辽宁省工信厅',
                region_code='210000',
                region_name='辽宁省',
                policy_type='研发创新',
                status='active',
                deadline=AS_OF + timedelta(days=60),
                raw_text='鼓励高校科研团队与企业组成创新联合体联合申报工控安全与工业软件关键技术攻关。',
                raw_text_available=True,
                content_status='full_text',
                auto_interpretation_enabled=True,
                eligible_subjects=['consortium'],
            ),
        ]
        for p in policies:
            s.merge(p)
        s.merge(m.PolicyIndustry(policy_id='POL-C917-ENT-ONLY', industry_code='I65', industry_name='软件和信息技术服务业'))
        s.merge(m.PolicyIndustry(policy_id='POL-C917-RT-LEAD', industry_code='M73', industry_name='研究和试验发展'))
        s.merge(m.PolicyIndustry(policy_id='POL-C917-LN-CONSORTIUM', industry_code='I65', industry_name='软件和信息技术服务业'))
        s.commit()

        # 企业主体匹配保持原逻辑
        actor = {'sub': 'admin', 'role': 'admin', 'tenant_id': 1}
        ent_dict = ent_svc.create_enterprise(
            s, 1,
            {
                'name': '双轨对照企业',
                'subject_type': 'enterprise',
                'region_code': '110000',
                'industry_code': 'I65',
                'policy_types': ['资质认定'],
                'keywords': ['网络安全'],
            },
            actor,
        )
        from backend.services.profile import confirm_profile
        confirm_profile(s, 1, ent_dict['id'], {
            'region_code': '110000', 'industry_code': 'I65',
            'policy_types': ['资质认定'], 'keywords': ['网络安全'],
        }, actor)

        m_ent = match_svc.query_matches(s, 1, profile_id=ent_dict['id'], as_of=AS_OF)
        ent_pids = {it['policy_id'] for it in m_ent['items']}
        assert 'POL-C917-ENT-ONLY' in ent_pids
        assert m_ent['counts']['subject_excluded'] == 0

        # 科研团队匹配：排除纯企业政策 + 命中独立牵头 + 跨区域辽宁 + 跨行业 I65 防误杀 + 产学研联合提示
        rt_dict = ent_svc.create_enterprise(
            s, 1,
            {
                'name': '北交大工控安全科研团队',
                'subject_type': 'research_team',
                'region_code': '110000',
                'industry_code': 'M73',
                'policy_types': ['研发创新'],
                'keywords': ['工业互联网安全'],
                'research_meta': _sample_research_meta(),
            },
            actor,
        )
        confirm_profile(s, 1, rt_dict['id'], {
            'subject_type': 'research_team',
            'region_code': '110000',
            'industry_code': 'M73',
            'policy_types': ['研发创新'],
            'keywords': ['工业互联网安全'],
            'research_meta': _sample_research_meta(),
        }, actor)
        ent_svc.activate_enterprise(s, 1, rt_dict['id'], actor)
        s.commit()

        m_rt = match_svc.query_matches(s, 1, profile_id=rt_dict['id'], as_of=AS_OF)
        assert m_rt['counts']['subject_excluded'] == 1
        by_pid = {it['policy_id']: it for it in m_rt['items']}
        assert 'POL-C917-ENT-ONLY' not in by_pid
        assert 'POL-C917-RT-LEAD' in by_pid
        assert 'POL-C917-LN-CONSORTIUM' in by_pid

        # 独立牵头标注
        assert by_pid['POL-C917-RT-LEAD']['application_mode_hint'] == '高校/科研团队可独立牵头'
        # 辽宁协同地区 + 跨行业 I65 防误杀放行 + 产学研联合申报标注 + 无裸编码
        ln_item = by_pid['POL-C917-LN-CONSORTIUM']
        assert '北京双湃智安科技有限公司' in (ln_item['application_mode_hint'] or '')
        assert '产学研联合申报' in (ln_item['application_mode_hint'] or '')
        reasons_joined = ' '.join(ln_item['match_reasons'])
        assert '协同地区匹配' in reasons_joined and '辽宁省' in reasons_joined
        assert '科研方向命中，跨行业参考' in reasons_joined
        assert '210000' not in reasons_joined and 'I65' not in reasons_joined
        assert isinstance(ln_item['score'], Decimal)

        # 刷新快照后 get_match_summary 保留 subject_excluded == 1
        match_svc.refresh_matches(s, 1, profile_id=rt_dict['id'], as_of=date.today(), actor=actor)
        s.commit()
        snap_sum = match_svc.get_match_summary(s, 1, as_of=date.today())
        assert snap_sum['source'] == 'snapshot'
        assert snap_sum['counts']['subject_excluded'] == 1


def test_c9_17_26_official_channels_and_target_subjects() -> None:
    channels = disc_svc.load_discovery_channels()
    assert len(channels) == 26
    for ch in channels:
        assert validate_source_url(ch['list_url']) == ch['list_url']
        assert isinstance(ch.get('target_subjects'), list)

    new_ids = {
        'CH-NAT-NSFC-GUIDE', 'CH-NAT-MOST-PLAN', 'CH-NAT-OSCCA-TZGG', 'CH-NAT-CAC-WXZW',
        'CH-NAT-MOE-WJ', 'CH-BJ-KW-TZGG', 'CH-BJ-JW-KYC', 'CH-LN-JYT-ZXTZ',
    }
    ch_map = {c['channel_id']: c for c in channels}
    assert new_ids.issubset(ch_map.keys())
    for cid in new_ids:
        assert len(ch_map[cid]['target_subjects']) >= 1


def test_c9_17_qa_context_react_and_batch_export_adaptive(
    client,
    session_factory,
    admin_token,
    auth_headers,
) -> None:
    ah = auth_headers(admin_token)
    with session_factory() as s:
        _seed_c917_dicts(s)
        s.merge(m.Policy(
            policy_id='POL-C917-EXP-1',
            title='京辽工业互联网安全产学研协同专项',
            issuer='工信部',
            document_no='工信科〔2026〕66号',
            region_code='210000',
            region_name='辽宁省',
            policy_type='研发创新',
            source_url='https://www.miit.gov.cn/p-c917',
            status='active',
            effective_from=AS_OF - timedelta(days=30),
            effective_to=AS_OF + timedelta(days=365),
            deadline=AS_OF + timedelta(days=60),
            raw_text='支持高校科研团队与企业产学研联合申报工业互联网安全与工控安全重点任务。',
            raw_text_available=True,
            content_status='full_text',
            auto_interpretation_enabled=True,
            eligible_subjects=['consortium'],
        ))
        s.merge(m.PolicyIndustry(policy_id='POL-C917-EXP-1', industry_code='I65', industry_name='软件和信息技术服务业'))
        s.commit()

    # 创建并激活确认科研团队
    r_ent = client.post(
        '/api/enterprises',
        json={
            'name': '北京交通大学工业互联网安全研究中心',
            'subject_type': 'research_team',
            'region_code': '110000',
            'industry_code': 'M73',
            'policy_types': ['研发创新'],
            'keywords': ['工业互联网安全', '工控安全'],
            'research_meta': _sample_research_meta(),
        },
        headers=ah,
    )
    assert r_ent.status_code == 201, r_ent.text
    eid = r_ent.json()['id']
    assert client.post(
        f'/api/enterprises/{eid}/profile/confirm',
        json={
            'subject_type': 'research_team',
            'region_code': '110000',
            'industry_code': 'M73',
            'policy_types': ['研发创新'],
            'keywords': ['工业互联网安全', '工控安全'],
            'research_meta': _sample_research_meta(),
        },
        headers=ah,
    ).status_code == 200
    assert client.post(f'/api/enterprises/{eid}/activate', headers=ah).status_code == 200

    # 1. qa._format_profile_context 与 ReAct tool_get_match_breakdown 输出中文且零裸码
    with session_factory() as s:
        ent = s.get(m.Enterprise, eid)
        prof = s.query(m.EnterpriseProfile).filter_by(enterprise_id=eid).first()
        ctx_str = qa_svc._format_profile_context(s, prof)
        assert '高校/科研团队' in ctx_str
        assert '北京交通大学工业互联网安全研究中心' in ctx_str
        assert '陶耀东' in ctx_str
        assert '辽宁省' in ctx_str and '沈阳市' in ctx_str
        assert '北京双湃智安科技有限公司' in ctx_str
        for raw_code in ('110000', '210000', '210100', 'M73'):
            assert raw_code not in ctx_str

        tctx = PolicyToolContext(
            session=s, tenant_id=1, question='有哪些适合我们团队的政策？',
            question_type='policy_fact', ent=ent, prof=prof,
        )
        ok_bd, sum_bd, obs_bd = tool_get_match_breakdown(1, tctx, {})
        assert ok_bd is True and '科研团队' in sum_bd
        assert '北京交通大学工业互联网安全研究中心' in obs_bd
        assert '产学研联合申报' in obs_bd
        for raw_code in ('110000', '210000', '210100', 'M73', 'POL-C917-EXP-1'):
            assert raw_code not in obs_bd

    # 2. POST /api/matches/export 自适应科研团队报告标题、中文文件名、画像摘要与申报方式提示
    resp = client.post(
        '/api/matches/export',
        json={'format': 'docx', 'as_of': AS_OF.isoformat()},
        headers=ah,
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers.get('x-export-count') == '1'
    cd = resp.headers.get('content-disposition', '')
    m_utf8 = re.search(r"filename\*=UTF-8''([^;]+)", cd)
    assert m_utf8 is not None
    decoded_name = unquote(m_utf8.group(1))
    assert decoded_name.startswith('科研团队有效可申报政策汇总_')

    doc = Document(io.BytesIO(resp.content))
    full_txt = '\n'.join(
        [p.text for p in doc.paragraphs]
        + [c.text for tbl in doc.tables for r in tbl.rows for c in r.cells]
    )
    assert '科研团队有效可申报政策汇总报告' in full_txt
    assert '北京交通大学工业互联网安全研究中心' in full_txt
    assert '陶耀东' in full_txt
    assert '工业互联网安全' in full_txt
    assert '北京双湃智安科技有限公司' in full_txt
    assert '产学研联合申报' in full_txt
    assert '辽宁省' in full_txt
    for forbidden in ('110000', '210000', '210100', 'M73', 'I65', 'POL-C917-EXP-1'):
        assert forbidden not in full_txt


def test_c9_17_version_and_frontend_source_markers() -> None:
    assert APP_VERSION == '1.0.0'
    pkg = ROOT / 'frontend/package.json'
    if pkg.is_file():
        assert json.loads(pkg.read_text(encoding='utf-8'))['version'] == '1.0.0'

    ent_vue = ROOT / 'frontend/src/views/EnterprisesView.vue'
    if ent_vue.is_file():
        txt = ent_vue.read_text(encoding='utf-8')
        assert '高校科研团队' in txt
        assert 'research_team' in txt
        assert '严禁输入手机号、邮箱、出生日期、身份证号、住址或财务/合同原件' in txt
        assert '@click="openSmartIntake()"' in txt
        assert "typeof prefillName === 'string'" in txt

    pc_vue = ROOT / 'frontend/src/components/ProfileCard.vue'
    if pc_vue.is_file():
        txt = pc_vue.read_text(encoding='utf-8')
        assert '科研团队' in txt
        assert 'research_team' in txt
        assert '依托高校 / 科研机构' in txt

    app_vue = ROOT / 'frontend/src/App.vue'
    if app_vue.is_file():
        txt = app_vue.read_text(encoding='utf-8')
        assert '科研团队' in txt
        assert 'sidebar-footer' not in txt
