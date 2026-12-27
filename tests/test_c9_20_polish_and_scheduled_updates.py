# -*- coding: utf-8 -*-
"""C9.20 · 全站收官抛光、深色主题适配、双主体检索与定时官网更新巡检测试（100% 离线）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend import auth as auth_mod
from backend import models as m
from backend.services.policy import import_manual_policy
from backend.services.policy_discovery import run_scheduled_patrol
from backend.services.search import search_all
from backend.version import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]


class _StreamResp:
    def __init__(self, status_code: int, headers: dict, body: bytes):
        self.status_code = status_code
        self.headers = headers
        self.content = body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def iter_bytes(self):
        yield self.content


class _StreamClient:
    def __init__(self, handler, **_kw):
        self._handler = handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def stream(self, method: str, url: str, **kwargs):
        return self._handler(method, url, **kwargs)


def _seed_c920_base(session) -> None:
    for rc, rn, lv, pc in (
        ('000000', '全国', 'national', None),
        ('110000', '北京市', 'provincial', '000000'),
        ('210000', '辽宁省', 'provincial', '000000'),
    ):
        session.merge(m.Region(region_code=rc, region_name=rn, level=lv, parent_code=pc))
    session.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', is_selectable=True))
    session.merge(m.Industry(industry_code='M73', industry_name='研究和试验发展', is_selectable=True))
    session.merge(m.PolicySource(
        source_id='SRC-C920-BJ',
        source_name='北京市科委定时巡检来源',
        publisher='北京市科学技术委员会',
        source_url='https://kw.beijing.gov.cn/',
        access_mode='official_fetch',
        level='provincial',
        region_scope='北京市',
        status='active',
        origin='ledger',
    ))


# ── 1. 定时巡检串联官网政策更新检测 ─────────────────────────────────────────────

def test_c9_20_scheduled_patrol_chains_official_update_skip_and_degrade(
    session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = tmp_path / 'storage_c920'
    storage.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage))
    monkeypatch.delenv('REDIS_URL', raising=False)
    monkeypatch.setenv('DISCOVERY_SCHEDULE_UPDATE_CHECK_LIMIT', '30')

    v1_html = (
        '<html><head><title>北京市工业软件研发补贴细则</title></head><body>'
        '<h1>北京市工业软件研发补贴细则</h1>'
        '<p>第一条 对北京市注册的软件企业给予年度研发资金补贴，最高支持100万元。</p>'
        '<p>第二条 申报主体须依法合规经营并按年度通知提交材料。</p>'
        '</body></html>'
    ).encode('utf-8')
    v2_html = (
        '<html><head><title>北京市工业软件研发补贴细则（2026修订版）</title></head><body>'
        '<h1>北京市工业软件研发补贴细则（2026修订版）</h1>'
        '<p>第一条 对北京市注册的软件企业给予年度研发资金补贴，最高支持250万元。</p>'
        '<p>第二条 申报主体须依法合规经营并按年度通知提交材料。</p>'
        '<p>第三条 新增支持高校科研团队与本市企业开展产学研联合申报。</p>'
        '</body></html>'
    ).encode('utf-8')
    list_html = b'<html><body><p>no new links today</p></body></html>'

    with session_factory() as s:
        _seed_c920_base(s)
        s.commit()
        imp = import_manual_policy(
            s,
            raw_bytes=v1_html,
            ext='.html',
            title='北京市工业软件研发补贴细则',
            source_id='SRC-C920-BJ',
            region_code='110000',
            policy_type='财政补贴',
            industry_codes=['I65'],
            source_url='https://kw.beijing.gov.cn/c920_v1.html',
            actor={'sub': 'admin', 'role': 'admin'},
        )
        s.commit()
        old_pid = imp['policy']['policy_id']
        old_pol = s.get(m.Policy, old_pid)
        old_raw_text = old_pol.raw_text
        old_sha = old_pol.raw_text_sha256

    monkeypatch.setattr(
        'backend.services.policy_discovery.load_discovery_channels',
        lambda: [{
            'channel_id': 'SCHED-C920-BJ',
            'source_id': 'SRC-C920-BJ',
            'source_name': '北京定时巡检测试栏目',
            'publisher': '北京市科委',
            'level': 'provincial',
            'region_code': '110000',
            'region_name': '北京市',
            'list_url': 'https://kw.beijing.gov.cn/list_c920.html',
            'default_policy_type': '研发创新',
            'link_pattern': r'\.html',
            'enabled': True,
        }],
    )

    fetched_urls: list[str] = []

    def _handler(_method: str, url: str, **_kw):
        fetched_urls.append(url)
        if url == 'https://kw.beijing.gov.cn/list_c920.html':
            return _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, list_html)
        if url == 'https://kw.beijing.gov.cn/c920_v1.html':
            return _StreamResp(200, {'content-type': 'text/html; charset=utf-8'}, v2_html)
        raise AssertionError(f'unexpected url fetched: {url}')

    resolver = lambda _h: ['114.114.114.114']
    factory = lambda **kw: _StreamClient(_handler, **kw)

    # 1.1 主路径：定时巡检自动串联官网更新检测 -> 新建修订版，旧版 superseded 原文完好
    res1 = run_scheduled_patrol(
        session_factory,
        interval_hours=24,
        resolver=resolver,
        http_client_factory=factory,
    )
    assert res1['skipped'] is False
    assert res1['run']['run_type'] == 'scheduled_patrol'
    assert res1['run']['status'] == 'completed'
    assert res1['update_check']['skipped'] is False
    assert res1['update_check']['checked'] == 1
    assert res1['update_check']['updated'] == 1
    assert res1['update_check']['failed'] == 0

    with session_factory() as s:
        old_after = s.get(m.Policy, old_pid)
        assert old_after is not None
        assert old_after.status == 'superseded'
        assert old_after.raw_text == old_raw_text
        assert old_after.raw_text_sha256 == old_sha

        new_pol = s.query(m.Policy).filter(m.Policy.revision_of == old_pid).first()
        assert new_pol is not None
        assert new_pol.supersedes == old_pid
        assert new_pol.status == 'active'
        assert new_pol.content_status == 'full_text'
        assert '250万元' in (new_pol.raw_text or '')

        # 清理定时运行记录以验证后续分支
        s.query(m.PolicyDiscoveryRun).delete()
        s.commit()

    # 1.2 DISCOVERY_SCHEDULE_UPDATE_CHECK_LIMIT=0 -> 安全跳过更新检测，仅抓栏目列表
    fetched_urls.clear()
    monkeypatch.setenv('DISCOVERY_SCHEDULE_UPDATE_CHECK_LIMIT', '0')
    res2 = run_scheduled_patrol(
        session_factory,
        interval_hours=24,
        resolver=resolver,
        http_client_factory=factory,
    )
    assert res2['skipped'] is False
    assert res2['run']['status'] == 'completed'
    assert res2['update_check']['skipped'] is True
    assert res2['update_check']['checked'] == 0
    assert fetched_urls == ['https://kw.beijing.gov.cn/list_c920.html']

    with session_factory() as s:
        s.query(m.PolicyDiscoveryRun).delete()
        s.commit()

    # 1.3 更新检测抛异常 -> 优雅降级，绝不中断主栏目巡检返回值与落库状态
    monkeypatch.setenv('DISCOVERY_SCHEDULE_UPDATE_CHECK_LIMIT', '30')
    monkeypatch.setattr(
        'backend.services.policy_update.check_policies_official_updates_batch',
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('simulated_update_boom')),
    )
    res3 = run_scheduled_patrol(
        session_factory,
        interval_hours=24,
        resolver=resolver,
        http_client_factory=factory,
    )
    assert res3['skipped'] is False
    assert res3['run']['run_type'] == 'scheduled_patrol'
    assert res3['run']['status'] == 'completed'
    assert res3['update_check']['skipped'] is False
    assert res3['update_check']['error'] == 'RuntimeError'
    assert res3['update_check']['failed'] == 1
    with session_factory() as s:
        assert s.query(m.PolicyDiscoveryRun).filter_by(run_id=res3['run']['run_id']).count() == 1


# ── 2. 全站检索适配高校科研团队与严格跨租户隔离 ────────────────────────────────

def test_c9_20_global_search_research_team_and_tenant_isolation(
    client,
    session_factory,
    admin_token,
    auth_headers,
) -> None:
    with session_factory() as s:
        _seed_c920_base(s)
        t2 = m.Tenant(code='c920_tenant_b', name='C920对比租户B', is_active=True)
        s.add(t2)
        s.flush()
        u2 = m.User(
            username='c920_user_b',
            display_name='租户B用户',
            role='reader',
            tenant_id=t2.id,
            password_hash=auth_mod.hash_password('UserBPass123!'),
            is_active=True,
            token_version=1,
        )
        s.add(u2)
        s.flush()

        # 租户 1 科研团队（正常未归档）
        rt1 = m.Enterprise(
            tenant_id=1,
            name='北京交通大学工业互联网安全研究中心',
            subject_type='research_team',
            region_code='110000',
            industry_code='M73',
            profile_status='confirmed',
            is_active=True,
        )
        s.add(rt1)
        s.flush()
        s.add(m.EnterpriseProfile(
            tenant_id=1,
            enterprise_id=rt1.id,
            region_code='110000',
            industry_code='M73',
            policy_types=['研发创新', '科研项目'],
            keywords=['工业互联网安全'],
            research_meta={
                'institution': '北京交通大学工业互联网安全研究中心',
                'leader_name': '陶耀东',
                'leader_title': '教授',
                'research_fields': ['工业互联网安全', '工业软件', '工控安全'],
                'academic_roles': ['专委会委员'],
                'prior_projects': ['国家重点研发计划'],
                'awards': ['省部级科技进步奖'],
                'collab_enterprises': ['北京双湃智安科技有限公司'],
                'secondary_regions': ['210000'],
            },
        ))

        # 租户 1 已归档科研团队（不应被检出）
        rt_arch = m.Enterprise(
            tenant_id=1,
            name='已归档工业软件研究组',
            subject_type='research_team',
            region_code='110000',
            industry_code='M73',
            profile_status='draft',
            is_active=False,
            archived_at=m._utc_now(),
        )
        s.add(rt_arch)
        s.flush()
        s.add(m.EnterpriseProfile(
            tenant_id=1,
            enterprise_id=rt_arch.id,
            region_code='110000',
            industry_code='M73',
            research_meta={'leader_name': '陶耀东', 'research_fields': ['工业软件']},
        ))

        # 租户 B 科研团队（跨租户严禁泄漏给租户 1，租户 B 仅能搜到自己）
        rt2 = m.Enterprise(
            tenant_id=t2.id,
            name='租户B保密工业软件团队',
            subject_type='research_team',
            region_code='110000',
            industry_code='M73',
            profile_status='confirmed',
            is_active=True,
        )
        s.add(rt2)
        s.flush()
        s.add(m.EnterpriseProfile(
            tenant_id=t2.id,
            enterprise_id=rt2.id,
            region_code='110000',
            industry_code='M73',
            research_meta={
                'institution': '租户B高校实验室',
                'leader_name': '陶耀东',
                'research_fields': ['工业软件'],
                'collab_enterprises': ['租户B协同公司'],
            },
        ))
        s.commit()
        t2_id = int(t2.id)
        tok_b = auth_mod.create_token('c920_user_b', 'reader', t2_id, user_id=int(u2.id), token_version=1)

    with session_factory() as s:
        # 空关键词提示升级为「主体画像」
        res_empty = search_all(s, 1, q='   ')
        assert res_empty['empty_hint'] == '请输入关键词以检索政策库、关注台账、问答记录与主体画像'

        # 搜索带头人姓名「陶耀东」-> 命中租户 1 科研团队，不泄漏租户 B 与归档记录
        res_leader = search_all(s, 1, q='陶耀东', category='enterprise')
        assert res_leader['total'] == 1
        hit_l = res_leader['items'][0]
        assert hit_l['title'] == '北京交通大学工业互联网安全研究中心'
        assert hit_l['category'] == 'enterprise'
        assert hit_l['category_label'] == '主体画像'
        assert hit_l['matched_field'] == '团队带头人'
        assert '高校科研团队' in hit_l['snippet']
        assert '当前激活画像' in hit_l['snippet']
        assert '科研团队' in hit_l['tags']

        # 搜索研究方向「工业软件」-> 命中租户 1 科研团队
        res_field = search_all(s, 1, q='工业软件', category='enterprise')
        assert res_field['total'] == 1
        assert res_field['items'][0]['title'] == '北京交通大学工业互联网安全研究中心'
        assert res_field['items'][0]['matched_field'] == '研究方向'

        # 搜索协同企业「北京双湃智安」-> 命中租户 1 科研团队
        res_collab = search_all(s, 1, q='北京双湃智安', category='enterprise')
        assert res_collab['total'] == 1
        assert res_collab['items'][0]['matched_field'] == '协同企业'

        # 租户 B 搜索「陶耀东」与「工业软件」-> 仅命中租户 B 自身团队
        res_b = search_all(s, t2_id, q='陶耀东', category='enterprise')
        assert res_b['total'] == 1
        assert res_b['items'][0]['title'] == '租户B保密工业软件团队'

    # HTTP 接口端到端验证租户隔离
    r1 = client.get('/api/search?q=工业软件&category=enterprise', headers=auth_headers(admin_token))
    assert r1.status_code == 200
    assert [it['title'] for it in r1.json()['items']] == ['北京交通大学工业互联网安全研究中心']

    r2 = client.get('/api/search?q=工业软件&category=enterprise', headers=auth_headers(tok_b))
    assert r2.status_code == 200
    assert [it['title'] for it in r2.json()['items']] == ['租户B保密工业软件团队']


# ── 3. 前端源码核查、深色主题去白块、锚点保护与版本 1.0.0 守卫 ─────────────────

def test_c9_20_frontend_polish_dark_theme_anchors_and_version_guard() -> None:
    # 3.1 版本号严格保持 1.0.0 不递增
    assert APP_VERSION == '1.0.0'
    pkg_path = ROOT / 'frontend/package.json'
    if pkg_path.is_file():
        assert json.loads(pkg_path.read_text(encoding='utf-8'))['version'] == '1.0.0'

    # 3.2 后端新增/修改文件卫生（严禁 print / DEMO_TENANT）
    for rel in ('backend/services/search.py', 'backend/services/policy_discovery.py'):
        txt = (ROOT / rel).read_text(encoding='utf-8')
        assert 'print(' not in txt, rel
        assert 'DEMO_TENANT' not in txt, rel

    # 3.3 MatchesView.vue：双主体摘要、subject_excluded 提示、URL query 同步、中性文案与旧锚点保护
    matches_path = ROOT / 'frontend/src/views/MatchesView.vue'
    if matches_path.is_file():
        m_txt = matches_path.read_text(encoding='utf-8')
        for marker in (
            'subject_excluded',
            '已按高校科研团队身份自动过滤',
            'route.query',
            'router.replace',
            'research_meta',
            '核心研究方向',
            '产学研协同企业',
            '调整主体画像',
            '批量导出有效政策',
            'matchApi.exportBatch',
            '.docx',
            '.csv',
            '批量生成一页纸',
        ):
            assert marker in m_txt, f'MatchesView.vue missing: {marker}'
        assert 'el-checkbox-group' not in m_txt

    # 3.4 MatchTier.vue：application_mode_hint 申报方式徽章
    tier_path = ROOT / 'frontend/src/components/MatchTier.vue'
    if tier_path.is_file():
        t_txt = tier_path.read_text(encoding='utf-8')
        assert 'application_mode_hint' in t_txt
        assert '独立牵头' in t_txt
        assert 'cleanPolicyTitle' in t_txt

    # 3.5 剩余 5 处标题脏后缀清洗全部接入 cleanPolicyTitle
    for rel in (
        'frontend/src/components/ClauseDiffDrawer.vue',
        'frontend/src/views/SearchView.vue',
        'frontend/src/components/DiscoveryPanel.vue',
        'frontend/src/components/DictionaryPanel.vue',
        'frontend/src/components/NotificationDrawer.vue',
    ):
        p = ROOT / rel
        if p.is_file():
            assert 'cleanPolicyTitle' in p.read_text(encoding='utf-8'), f'{rel} missing cleanPolicyTitle'

    # 3.6 深色主题对比度修复：3 个文件 <style> 严禁残留硬编码浅色白块
    forbidden_light_hex = ('#ffffff', '#f8fafc', '#fef3c7', '#fffbeb', '#f0f9ff', '#fee2e2')
    for rel in (
        'frontend/src/views/CalendarView.vue',
        'frontend/src/views/PolicyDetailView.vue',
        'frontend/src/components/ClauseDiffDrawer.vue',
    ):
        p = ROOT / rel
        if p.is_file():
            txt = p.read_text(encoding='utf-8')
            style_part = txt.split('<style', 1)[1].lower()
            for hx in forbidden_light_hex:
                assert hx not in style_part, f'{rel} style still contains hardcoded light color {hx}'
            assert 'var(--card)' in style_part

    # 3.7 路由标签页标题同步与双主体文案清理
    router_path = ROOT / 'frontend/src/router/index.ts'
    if router_path.is_file():
        r_txt = router_path.read_text(encoding='utf-8')
        assert "title: '主体画像'" in r_txt
        assert "title: '一页纸速递'" in r_txt
        assert 'router.afterEach' in r_txt
        assert 'document.title' in r_txt

    app_path = ROOT / 'frontend/src/App.vue'
    if app_path.is_file():
        assert '搜索政策 / 台账 / 问答 / 主体…' in app_path.read_text(encoding='utf-8')

    ov_path = ROOT / 'frontend/src/views/OverviewView.vue'
    if ov_path.is_file():
        ov_txt = ov_path.read_text(encoding='utf-8')
        assert '输入企业或科研团队名称，如：北京双湃智安' in ov_txt
        assert '当前激活科研团队画像' in ov_txt
        assert 'Decimal' not in ov_txt and '0-Token' not in ov_txt

    ent_path = ROOT / 'frontend/src/views/EnterprisesView.vue'
    if ent_path.is_file():
        e_txt = ent_path.read_text(encoding='utf-8')
        assert 'confirmedGuideSubjectType' in e_txt
        assert '画像已确认完成' in e_txt

    # 3.8 窄列防折行、时间戳格式化、审计中文补齐与政策库批量治理下拉
    users_path = ROOT / 'frontend/src/views/UsersManageView.vue'
    if users_path.is_file():
        u_txt = users_path.read_text(encoding='utf-8')
        assert u_txt.count('label="ID" width="86"') == 2

    sc_path = ROOT / 'frontend/src/components/SelfCheckPanel.vue'
    if sc_path.is_file():
        sc_txt = sc_path.read_text(encoding='utf-8')
        assert 'function formatTime' in sc_txt
        assert 'formatTime(ver.created_at)' in sc_txt

    audit_path = ROOT / 'frontend/src/views/AuditLogView.vue'
    if audit_path.is_file():
        a_txt = audit_path.read_text(encoding='utf-8')
        for key, label in (
            ('policy_backfill_full_text', '补齐政策正文'),
            ('policy_update_checked', '检测官网更新'),
            ('policy_update_detected', '发现官网新版政策'),
            ('enterprise_smart_intake', '主体智能建档'),
        ):
            assert key in a_txt and label in a_txt, (key, label)

    pol_path = ROOT / 'frontend/src/views/PoliciesView.vue'
    if pol_path.is_file():
        p_txt = pol_path.read_text(encoding='utf-8')
        for marker in ('批量治理', '<el-dropdown', '批量补抓仅外链', '批量检测官网更新', '一键抓正文', '上传补齐'):
            assert marker in p_txt, f'PoliciesView.vue missing: {marker}'
