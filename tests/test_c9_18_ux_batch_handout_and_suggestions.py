# -*- coding: utf-8 -*-
"""C9.18 · 全站前端精修、动态追问协议与批量一页纸打印测试（100% 离线）。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re

from backend import models as m
from backend.services import enterprise as ent_svc
from backend.services import policy as pol_svc
from backend.services import profile as prof_svc
from backend.services import qa as qa_svc
from backend.version import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]


def _seed_c918_dicts(session) -> None:
    for rc, rn, lv, pc in (
        ('000000', '全国', 'national', None),
        ('110000', '北京市', 'provincial', '000000'),
        ('210000', '辽宁省', 'provincial', '000000'),
    ):
        session.merge(m.Region(region_code=rc, region_name=rn, level=lv, parent_code=pc))
    session.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', is_selectable=True))
    session.merge(m.Industry(industry_code='M73', industry_name='研究和试验发展', is_selectable=True))


# ── 1. 标题脏后缀清洗（后端 + 前端 utils 源码校验） ───────────────────────────

def test_c9_18_clean_policy_title_and_frontend_util() -> None:
    cases = [
        ('北京市关于加快智能体引领发展的若干措施_政策文件', '北京市关于加快智能体引领发展的若干措施'),
        ('北京市高新技术企业扶持办法_政策解读', '北京市高新技术企业扶持办法'),
        ('《北京市关于加快智能体引领发展的若干措施》政策解读_政策解读', '《北京市关于加快智能体引领发展的若干措施》'),
        ('中关村示范区支持政策 - 政策文件', '中关村示范区支持政策'),
        ('工信部专项项目申报指南__通知公告', '工信部专项项目申报指南'),
        ('科研项目指南— 政策解读_政策文件', '科研项目指南'),
        # 正常标题严禁误伤
        ('关于开展政策解读工作的通知', '关于开展政策解读工作的通知'),
        ('北京市高新技术企业政策文件汇编', '北京市高新技术企业政策文件汇编'),
        # 剥离为空时回退原文本
        ('_政策文件', '_政策文件'),
    ]
    for raw, expected in cases:
        assert pol_svc.clean_policy_title(raw) == expected

    ts_path = ROOT / 'frontend/src/utils/policyTitle.ts'
    assert ts_path.is_file()
    ts_txt = ts_path.read_text(encoding='utf-8')
    assert 'export function cleanPolicyTitle' in ts_txt
    assert '政策文件' in ts_txt and '政策解读' in ts_txt and '通知公告' in ts_txt


# ── 2. 动态追问解析、清洗、回落与流式零泄露 ──────────────────────────────────

def test_c9_18_dynamic_suggestions_parse_sanitize_fallback_and_stream_no_leak(
    session_factory,
) -> None:
    # 2.1 _parse_stream_output 保持 2 元组兼容（保护旧单测）
    ans2, cites2 = qa_svc._parse_stream_output(
        '这是自然语言正文。\n---CITATIONS_JSON---\n'
        '{"citations": [{"clause_id": "CL-1", "char_start": 0, "char_end": 4, "quote": "测试正文"}], '
        '"suggested_questions": ["1. 这项政策的申报截止时间是什么？", "2. 需要准备哪些申报材料？"]}'
    )
    assert ans2 == '这是自然语言正文。'
    assert isinstance(cites2, list) and len(cites2) == 1

    # 2.2 _parse_stream_output_with_suggestions 清洗序号、过滤过短/内部词、去重、最多 3 条
    ans3, cites3, sugg3 = qa_svc._parse_stream_output_with_suggestions(
        '这是回答正文。\n---CITATIONS_JSON---\n'
        + json.dumps({
            'citations': [{'clause_id': 'CL-1', 'char_start': 0, 'char_end': 4, 'quote': '测试正文'}],
            'suggested_questions': [
                '1. 申报需要满足哪些核心研发投入比例要求？',
                '短',
                '2. 申报需要满足哪些核心研发投入比例要求？',
                '• 如何对照条款核查本单位的资质缺口？',
                '请检查 clause_id 的偏移',
                '3. 该政策与市级同类补贴是否可以叠加申报？',
                '4. 超过三条上限的第四条应该被截断掉吗？',
            ],
        }, ensure_ascii=False)
    )
    assert ans3 == '这是回答正文。'
    assert len(cites3) == 1
    assert sugg3 == [
        '申报需要满足哪些核心研发投入比例要求？',
        '如何对照条款核查本单位的资质缺口？',
        '该政策与市级同类补贴是否可以叠加申报？',
    ]

    # 2.3 兼容裸数组 [] -> 回落为空列表
    ans_arr, cites_arr, sugg_arr = qa_svc._parse_stream_output_with_suggestions(
        '正文回答。\n---CITATIONS_JSON---\n[{"clause_id": "CL-2", "char_start": 0, "char_end": 2, "quote": "原文"}]'
    )
    assert ans_arr == '正文回答。'
    assert len(cites_arr) == 1 and sugg_arr == []

    # 2.4 端到端流式问答：动态追问优先落库，且流式 delta 绝不泄露 ---CITATIONS_JSON--- 或追问 JSON
    class _StreamDynamicMock:
        def chat_stream(self, messages, **kwargs):
            full = (
                '结合一般政策经验，建议先确认申报主体与截止时间。'
                '\n---CITATIONS_JSON---\n'
                '{"citations": [], "suggested_questions": ['
                '"1. 北京市有哪些常年受理的研发补贴政策？", '
                '"2. 申报前需要优先核验哪些基础条件？"'
                ']}'
            )
            for i in range(0, len(full), 9):
                yield {'type': 'delta', 'text': full[i:i + 9]}
            yield {'type': 'final', 'response': None}

    class _StreamFallbackMock:
        def chat_stream(self, messages, **kwargs):
            full = '这是一条未带动态追问的普通回答。\n---CITATIONS_JSON---\n[]'
            yield {'type': 'delta', 'text': full}
            yield {'type': 'final', 'response': None}

    with session_factory() as s:
        _seed_c918_dicts(s)
        s.commit()
        actor = {'sub': 'admin', 'role': 'admin', 'tenant_id': 1, 'uid': 1}

        deltas: list[str] = []
        done_payload = None
        for evt in qa_svc.ask_policy_qa_stream(
            s, 1, '研发补贴一般怎么准备？', actor=actor, llm_client=_StreamDynamicMock(),
        ):
            if evt['event'] == 'delta':
                deltas.append(evt['data']['text'])
            elif evt['event'] == 'done':
                done_payload = evt['data']

        streamed_text = ''.join(deltas)
        assert '---CITATIONS_JSON---' not in streamed_text
        assert 'suggested_questions' not in streamed_text
        assert '北京市有哪些常年受理的研发补贴政策？' not in streamed_text
        assert done_payload is not None
        assert done_payload['suggested_questions'] == [
            '北京市有哪些常年受理的研发补贴政策？',
            '申报前需要优先核验哪些基础条件？',
        ]

        # 空数组回落确定性模板
        done_fb = None
        for evt in qa_svc.ask_policy_qa_stream(
            s, 1, '申报材料要注意什么？', actor=actor, llm_client=_StreamFallbackMock(),
        ):
            if evt['event'] == 'done':
                done_fb = evt['data']
        assert done_fb is not None
        assert len(done_fb['suggested_questions']) >= 2


# ── 3. POST /api/handout/batch 接口、隔离与双主体公开信息 ────────────────────

def test_c9_18_batch_handout_api_security_filtering_and_research_meta(
    client,
    session_factory,
    admin_token,
    auth_headers,
) -> None:
    # 3.1 未登录 -> 401
    assert client.post('/api/handout/batch', json={}).status_code == 401

    from backend import auth as auth_mod
    ah = auth_headers(admin_token)
    with session_factory() as s:
        t2 = s.query(m.Tenant).filter(m.Tenant.code == 'c918_t2').first()
        if t2 is None:
            t2 = m.Tenant(code='c918_t2', name='第二测试租户', is_active=True)
            s.add(t2)
            s.flush()
        u2 = m.User(
            username='c918_t2_user',
            display_name='二租户用户',
            password_hash=auth_mod.hash_password('UserPass123!'),
            role='reader',
            tenant_id=t2.id,
            is_active=True,
            token_version=1,
        )
        s.add(u2)
        s.commit()
        t2_token = auth_mod.create_token(u2.username, u2.role, t2.id, user_id=u2.id, token_version=u2.token_version)
    t2h = auth_headers(t2_token)

    # 3.2 非 JSON -> 415；query / body 传 tenant_id -> 422
    assert client.post(
        '/api/handout/batch',
        content='plain text',
        headers={**ah, 'Content-Type': 'text/plain'},
    ).status_code == 415
    r_q_tid = client.post('/api/handout/batch?tenant_id=1', json={}, headers=ah)
    assert r_q_tid.status_code == 422
    r_b_tid = client.post('/api/handout/batch', json={'tenant_id': 1}, headers=ah)
    assert r_b_tid.status_code == 422

    today = date.today()
    with session_factory() as s:
        _seed_c918_dicts(s)
        actor = {'sub': 'admin', 'role': 'admin', 'tenant_id': 1}
        rt = ent_svc.create_enterprise(
            s, 1,
            {
                'name': '北交大工控安全科研团队',
                'subject_type': 'research_team',
                'region_code': '110000',
                'industry_code': 'M73',
                'policy_types': ['研发创新'],
                'keywords': ['工业互联网安全'],
                'research_meta': {
                    'institution': '北京交通大学工业互联网安全研究中心',
                    'leader_name': '陶耀东',
                    'leader_title': '教授',
                    'research_fields': ['工业互联网安全', '工控安全'],
                    'collab_enterprises': ['北京双湃智安科技有限公司'],
                    'secondary_regions': ['210000'],
                },
            },
            actor,
        )
        prof_svc.confirm_profile(
            s, 1, rt['id'],
            {
                'subject_type': 'research_team',
                'region_code': '110000',
                'industry_code': 'M73',
                'policy_types': ['研发创新'],
                'keywords': ['工业互联网安全'],
                'research_meta': {
                    'institution': '北京交通大学工业互联网安全研究中心',
                    'leader_name': '陶耀东',
                    'leader_title': '教授',
                    'research_fields': ['工业互联网安全', '工控安全'],
                    'collab_enterprises': ['北京双湃智安科技有限公司'],
                    'secondary_regions': ['210000'],
                },
            },
            actor,
        )
        ent_svc.activate_enterprise(s, 1, rt['id'], actor)
        rt_id = rt['id']

        # 准备 4 篇政策：已发布解读 / 待人工复核 / 未生成解读 / 仅外链
        for pid, title, cstatus in (
            ('POL-BH-PUB', '工业互联网安全重点研发专项_政策文件', 'full_text'),
            ('POL-BH-PEND', '北京市科研协同创新项目指南', 'full_text'),
            ('POL-BH-NONE', '工控安全基础研究资助办法', 'full_text'),
            ('POL-BH-LINK', '仅外链科研专项通知', 'link_only'),
        ):
            is_link = cstatus == 'link_only'
            s.merge(m.Policy(
                policy_id=pid,
                title=title,
                issuer='北京市科委',
                region_code='110000',
                region_name='北京市',
                policy_type='研发创新',
                source_url=f'https://kw.beijing.gov.cn/{pid}',
                status='active',
                deadline=today + timedelta(days=45),
                raw_text=None if is_link else '支持高校科研团队开展工业互联网安全研究。',
                raw_text_available=not is_link,
                content_status=cstatus,
                body_status_label='正文待补充（仅外链）' if is_link else None,
                auto_interpretation_enabled=not is_link,
                eligible_subjects=['research_team', 'consortium'],
            ))

        s.add(m.PolicyInterpretation(
            tenant_id=1,
            enterprise_id=rt_id,
            policy_id='POL-BH-PUB',
            policy_version='v1',
            status='published',
            is_current=True,
            sections=[
                {'section': '一句话结论', 'content': '支持高校科研团队独立牵头申报。'},
                {'section': '谁可能受影响', 'content': '高校及科研院所。'},
                {'section': '关键条件与时间', 'content': '按指南周期申报。'},
                {'section': '下一步建议', 'content': '准备研究方案与前期成果清单。'},
                {'section': '原文出处', 'content': '第一条。'},
            ],
            citations=[],
            published_at=datetime.now(),
        ))
        s.add(m.PolicyInterpretation(
            tenant_id=1,
            enterprise_id=rt_id,
            policy_id='POL-BH-PEND',
            policy_version='v1',
            status='pending_review',
            is_current=True,
            sections=[{'section': '一句话结论', 'content': '待复核草稿严禁透出'}],
            citations=[],
        ))
        s.commit()

    # 3.3 跨租户 profile_id -> 404
    r_cross = client.post(
        '/api/handout/batch',
        json={'profile_id': rt_id, 'policy_ids': ['POL-BH-PUB']},
        headers=t2h,
    )
    assert r_cross.status_code == 404

    # 3.4 混合 4 篇政策：仅 1 篇已发布进 items，其余 3 篇进 skipped 且附中性中文 reason_label（绝不泄待复核草稿）
    r_ok = client.post(
        '/api/handout/batch',
        json={'policy_ids': ['POL-BH-PUB', 'POL-BH-PEND', 'POL-BH-NONE', 'POL-BH-LINK']},
        headers=ah,
    )
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    assert body['total_requested'] == 4
    assert body['published_count'] == 1
    assert body['skipped_count'] == 3
    assert [it['policy']['policy_id'] for it in body['items']] == ['POL-BH-PUB']
    assert '待复核草稿严禁透出' not in r_ok.text

    sk_map = {sk['policy_id']: sk for sk in body['skipped']}
    assert sk_map['POL-BH-PEND']['absent_reason'] == 'pending_review'
    assert sk_map['POL-BH-PEND']['reason_label'] == '待人工复核'
    assert sk_map['POL-BH-NONE']['absent_reason'] == 'not_generated'
    assert sk_map['POL-BH-NONE']['reason_label'] == '尚未生成已发布解读'
    assert sk_map['POL-BH-LINK']['absent_reason'] == 'link_only'
    assert sk_map['POL-BH-LINK']['reason_label'] == '正文待补充（仅外链）'

    # 3.5 enterprise 字段含 subject_type 与科研团队公开信息（零 PII）
    ent_out = body['enterprise']
    assert ent_out['subject_type'] == 'research_team'
    assert ent_out['research_meta']['institution'] == '北京交通大学工业互联网安全研究中心'
    assert ent_out['research_meta']['leader_name'] == '陶耀东'
    assert '辽宁省' in (ent_out['research_meta'].get('secondary_region_names') or [])
    for pii_key in ('phone', 'email', 'mobile', 'birthday', 'address'):
        assert pii_key not in ent_out['research_meta']


# ── 4. 前端源码精修、旧锚点保护与版本号 1.0.0 守卫 ──────────────────────────

def test_c9_18_frontend_source_refinements_anchors_and_version_guard() -> None:
    app_txt = (ROOT / 'frontend/src/App.vue').read_text(encoding='utf-8')
    assert 'el-config-provider' in app_txt
    assert 'zhCn' in app_txt
    assert '主体画像' in app_txt
    assert 'sidebar-footer' not in app_txt
    assert 'sidebar-version' in app_txt

    comp_dts = (ROOT / 'frontend/components.d.ts').read_text(encoding='utf-8')
    assert 'ElConfigProvider' in comp_dts
    assert 'ElTooltip' in comp_dts

    overview_txt = (ROOT / 'frontend/src/views/OverviewView.vue').read_text(encoding='utf-8')
    assert 'Decimal' not in overview_txt
    assert '0-Token' not in overview_txt
    assert '当前激活科研团队画像' in overview_txt

    ent_txt = (ROOT / 'frontend/src/views/EnterprisesView.vue').read_text(encoding='utf-8')
    assert '<h2>主体画像</h2>' in ent_txt
    assert '新建主体' in ent_txt
    assert 'width="176"' in ent_txt

    audit_txt = (ROOT / 'frontend/src/views/AuditLogView.vue').read_text(encoding='utf-8')
    assert audit_txt.count('width="86"') >= 2
    assert audit_txt.count('width="145"') >= 2
    m_status_w = re.search(r'trafficStatusFilter[\s\S]{0,180}width:\s*(\d+)px', audit_txt)
    assert m_status_w is not None and int(m_status_w.group(1)) >= 165
    assert 'formatAuditDetail' in audit_txt

    sources_txt = (ROOT / 'frontend/src/components/SourcesPanel.vue').read_text(encoding='utf-8')
    assert '.ac.cn' in sources_txt
    assert 'accessModeLabel' in sources_txt and '手动导入' in sources_txt

    disc_txt = (ROOT / 'frontend/src/components/DiscoveryPanel.vue').read_text(encoding='utf-8')
    assert '科研/基金' in disc_txt
    assert 'subjectTab' in disc_txt

    review_txt = (ROOT / 'frontend/src/views/AdminReviewView.vue').read_text(encoding='utf-8')
    assert '含语义提示（已通过）' in review_txt
    assert '仅语义待核（可直接通过）' in review_txt
    assert 'cleanPolicyTitle' in review_txt

    dict_txt = (ROOT / 'frontend/src/components/DictionaryPanel.vue').read_text(encoding='utf-8')
    assert "ref<DictionaryType>('department')" in dict_txt
    assert 'coreDetail' in dict_txt

    matches_txt = (ROOT / 'frontend/src/views/MatchesView.vue').read_text(encoding='utf-8')
    assert '批量生成一页纸' in matches_txt

    handout_txt = (ROOT / 'frontend/src/views/HandoutView.vue').read_text(encoding='utf-8')
    assert 'batch-sheet' in handout_txt
    assert 'break-after: page' in handout_txt
    assert 'el-collapse' not in handout_txt
    # 保护 test_c9_7a 全部 4 个锚点与 test_c9_15 全部 3 个锚点
    for anchor in (
        'dedupedCitations',
        'rgba(15, 23, 42, 0.035)',
        'top: 108px;',
        'grid-template-columns: repeat(3, minmax(0, 1fr))',
        'no-print',
        '/matches',
        '前往批量导出',
    ):
        assert anchor in handout_txt, f'Missing anchor in HandoutView.vue: {anchor}'

    qa_txt = (ROOT / 'frontend/src/views/QaView.vue').read_text(encoding='utf-8')
    assert 'RESEARCH_QUICK_QUESTIONS' in qa_txt
    assert 'cleanPolicyTitle' in qa_txt
    assert 'is-refused' not in qa_txt
    assert '携带最近' not in qa_txt

    # 8 个全站政策展示页全部接入 cleanPolicyTitle
    for rel in (
        'frontend/src/views/PoliciesView.vue',
        'frontend/src/components/MatchTier.vue',
        'frontend/src/views/WatchlistView.vue',
        'frontend/src/views/CalendarView.vue',
        'frontend/src/views/HandoutView.vue',
        'frontend/src/views/AdminReviewView.vue',
        'frontend/src/views/PolicyDetailView.vue',
        'frontend/src/views/QaView.vue',
    ):
        txt = (ROOT / rel).read_text(encoding='utf-8')
        assert 'cleanPolicyTitle' in txt, f'{rel} missing cleanPolicyTitle'

    # 版本号严格保持 1.0.0 不递增
    assert APP_VERSION == '1.0.0'
    pkg = json.loads((ROOT / 'frontend/package.json').read_text(encoding='utf-8'))
    assert pkg['version'] == '1.0.0'
