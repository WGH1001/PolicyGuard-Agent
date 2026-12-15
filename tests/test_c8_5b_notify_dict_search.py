# -*- coding: utf-8 -*-
"""C8.5b · 多类型通知中心、字典管理与全站联合检索排序专项测试（全离线 0-Token）。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path

from backend.auth import create_token, hash_password
from backend.models import (
    ApplicationWindow,
    AuditLog,
    Enterprise,
    EnterpriseProfile,
    Industry,
    Policy,
    PolicyClause,
    PolicyFile,
    QaRecord,
    Region,
    Tenant,
    User,
    UserNotification,
    WatchlistItem,
)
from backend.services.calendar import sync_calendar_obligations
from backend.services.interpretation import generate_interpretation
from backend.services.notifications import (
    create_notification_safe,
    sanitize_notification_text,
)
from backend.services.review import decide_review
from backend.services.watchlist import claim_watchlist_item
from scripts.migrate_c8_5b_notify_dict_search import migrate

ROOT = Path(__file__).resolve().parents[1]


def _seed_tenant_b(session_factory):
    with session_factory() as s:
        tb = Tenant(code='tenant_b', name='租户B企业', is_active=True)
        s.add(tb)
        s.flush()
        ub = User(
            username='user_b',
            display_name='租户B用户',
            role='reader',
            tenant_id=tb.id,
            password_hash=hash_password('UserBPass123!'),
            is_active=True,
            token_version=1,
        )
        ub_admin = User(
            username='admin_b',
            display_name='租户B管理员',
            role='admin',
            tenant_id=tb.id,
            password_hash=hash_password('AdminBPass123!'),
            is_active=True,
            token_version=1,
        )
        s.add_all([ub, ub_admin])
        s.commit()
        return int(tb.id), int(ub.id), int(ub_admin.id)


def _seed_policy_with_clause(session, tmp_path: Path, *, policy_id: str, title: str, status: str = 'active', content_status: str = 'full_text', deadline=None, published_at=None):
    if session.get(Region, '110000') is None:
        session.add(Region(region_code='110000', region_name='北京市', level='provincial'))
    if session.get(Industry, 'I65') is None:
        session.add(Industry(industry_code='I65', industry_name='软件和信息技术服务业', is_selectable=True))
    text_body = f'{title}。企业应满足相关研发条件并于截止日前完成备案申报。'
    raw_bytes = text_body.encode('utf-8')
    sha = hashlib.sha256(raw_bytes).hexdigest()
    f_path = tmp_path / f'{policy_id}.txt'
    f_path.write_bytes(raw_bytes)
    pol = Policy(
        policy_id=policy_id,
        title=title,
        issuer='北京市科学技术委员会',
        document_no='京科发〔2026〕99号',
        policy_type='研发创新',
        region_code='110000',
        region_name='北京市',
        status=status,
        content_status=content_status,
        body_status_label=('正文待补充（仅外链）' if content_status == 'link_only' else None),
        auto_interpretation_enabled=(content_status == 'full_text'),
        raw_text=(None if content_status == 'link_only' else text_body),
        raw_text_available=(content_status == 'full_text'),
        raw_text_sha256=(None if content_status == 'link_only' else sha),
        deadline=deadline,
        published_at=published_at,
    )
    session.add(pol)
    session.flush()
    if content_status == 'full_text':
        pf = PolicyFile(
            file_id=f'{policy_id}-f1',
            policy_id=policy_id,
            role='main',
            storage_key=str(f_path),
            sha256=sha,
            extracted_sha256=sha,
            extracted_text=text_body,
            mime_type='text/plain',
            parse_status='ok',
            origin='manual_import',
        )
        session.add(pf)
        session.flush()
        session.add(PolicyClause(
            clause_id=f'{policy_id}-c1',
            policy_id=policy_id,
            file_id=pf.file_id,
            seq=1,
            clause_no='第一条',
            char_start=0,
            char_end=len(text_body),
            text=text_body,
            source_sha256=sha,
            origin='manual_import',
        ))
        session.flush()
    return pol


def test_notification_sanitization_and_isolation(client, session_factory, admin_token, reader_token, auth_headers):
    dirty = '密码：Secret999! token=abc123 Bearer eyJfoo sk-1234567890abcd 手机13800138000 邮箱test@example.com'
    clean = sanitize_notification_text(dirty)
    assert 'Secret999!' not in clean
    assert 'abc123' not in clean
    assert 'eyJfoo' not in clean
    assert 'sk-1234567890abcd' not in clean
    assert '13800138000' not in clean
    assert 'test@example.com' not in clean

    tb_id, ub_id, _ = _seed_tenant_b(session_factory)
    tok_b = create_token('user_b', 'reader', tb_id, user_id=ub_id, token_version=1)

    with session_factory() as s:
        admin_u = s.query(User).filter_by(username='admin').first()
        reader_u = s.query(User).filter_by(username='reader').first()
        create_notification_safe(
            s, tenant_id=1, recipient_user_id=admin_u.id, category='task_progress',
            title='管理员专属通知', content='仅管理员可见', related_type='policy',
        )
        create_notification_safe(
            s, tenant_id=1, recipient_user_id=reader_u.id, category='other',
            title='普通用户通知', content='仅普通用户可见', related_type='watchlist',
        )
        create_notification_safe(
            s, tenant_id=tb_id, recipient_user_id=ub_id, category='review',
            title='租户B通知', content='仅租户B可见', related_type='review',
        )
        s.commit()

    # 各自只看到自己的通知
    adm_list = client.get('/api/notifications', headers=auth_headers(admin_token)).json()
    assert adm_list['total'] == 1
    adm_nid = adm_list['items'][0]['notification_id']
    assert adm_list['items'][0]['title'] == '管理员专属通知'
    assert 'related_id' not in adm_list['items'][0]

    # 跨用户（同租户）标记已读 -> 404
    assert client.post(f'/api/notifications/{adm_nid}/read', headers=auth_headers(reader_token)).status_code == 404
    # 跨租户标记已读 -> 404
    assert client.post(f'/api/notifications/{adm_nid}/read', headers=auth_headers(tok_b)).status_code == 404

    # 本人标记已读 -> 200
    assert client.post(f'/api/notifications/{adm_nid}/read', headers=auth_headers(admin_token)).status_code == 200
    after = client.get('/api/notifications', headers=auth_headers(admin_token)).json()
    assert after['unread_count'] == 0

    # 按分类一键已读
    r_all = client.post('/api/notifications/read-all', headers=auth_headers(reader_token), json={'category': 'other'})
    assert r_all.status_code == 200 and r_all.json()['updated'] == 1


def test_four_business_notification_hooks_privacy_and_dedupe(client, session_factory, tmp_path, admin_token, auth_headers):
    tb_id, ub_id, _ = _seed_tenant_b(session_factory)
    secret_ent_name = '秘密测试企业XYZ绝不外泄'

    class _BadQuoteLlm:
        def chat(self, *args, **kwargs):
            # 故意输出不合法引文触发 citation_gate 失败入队复核
            sections = [
                {'section': s, 'content': '测试内容', 'citations': [{'clause_id': 'POL-PRIV-1-c1', 'char_start': 0, 'char_end': 4, 'quote': '伪造引文'}]}
                for s in ('适用对象', '支持内容', '申报条件', '材料与流程', '时限与风险')
            ]
            return json.dumps({'sections': sections}, ensure_ascii=False)

    with session_factory() as s:
        _seed_policy_with_clause(
            s, tmp_path, policy_id='POL-PRIV-1', title='首都创新研发支持办法',
            status='active', deadline=date.today() + timedelta(days=1),
        )
        _seed_policy_with_clause(
            s, tmp_path, policy_id='POL-OLD-1', title='旧版已废止补贴细则',
            status='repealed',
        )
        ent_b = Enterprise(
            tenant_id=tb_id, name=secret_ent_name, region_code='110000',
            industry_code='I65', profile_status='confirmed', is_active=True,
        )
        s.add(ent_b)
        s.flush()
        s.add(EnterpriseProfile(
            tenant_id=tb_id, enterprise_id=ent_b.id, region_code='110000',
            industry_code='I65', confirmed_at=datetime.now(),
        ))
        s.commit()

        # 1) 租户 B 触发解读生成失败 -> 入队复核 + 任务进度通知 + 平台主租户审核员通知（不含企业名）
        res = generate_interpretation(
            s, tb_id, 'POL-PRIV-1',
            actor={'sub': 'user_b', 'role': 'reader', 'tenant_id': tb_id},
            llm_client=_BadQuoteLlm(),
        )
        assert res['status'] == 'pending_review'
        review_code = res['review_code']

        # 2) 租户 B 认领非现行政策 + 认领临期政策 -> 同步日历两次（验证去重）
        claim_watchlist_item(
            s, tb_id, policy_id='POL-OLD-1',
            actor={'sub': 'user_b', 'role': 'reader', 'tenant_id': tb_id},
        )
        claim_watchlist_item(
            s, tb_id, policy_id='POL-PRIV-1',
            actor={'sub': 'user_b', 'role': 'reader', 'tenant_id': tb_id},
        )
        sync_calendar_obligations(
            s, tb_id, as_of=date.today(),
            actor={'sub': 'user_b', 'role': 'reader', 'tenant_id': tb_id},
        )
        sync_calendar_obligations(
            s, tb_id, as_of=date.today(),
            actor={'sub': 'user_b', 'role': 'reader', 'tenant_id': tb_id},
        )

        # 3) 审结驳回 -> 仅通知租户 B（不泄漏给租户 1 的普通用户 reader）
        decide_review(
            s, review_code, 'reject',
            actor={'sub': 'admin', 'role': 'admin', 'tenant_id': 1},
            note='引文不符',
        )
        s.commit()

        # 核验跨租户审核隐私红线
        reviewer_u = s.query(User).filter_by(username='reviewer').first()
        rev_notifs = s.query(UserNotification).filter_by(tenant_id=1, recipient_user_id=reviewer_u.id, category='review').all()
        assert len(rev_notifs) == 1
        assert '首都创新研发支持办法' in rev_notifs[0].content
        assert secret_ent_name not in rev_notifs[0].content
        assert secret_ent_name not in rev_notifs[0].title

        # 租户 1 的普通用户不应收到租户 B 审结通知
        reader_u = s.query(User).filter_by(username='reader').first()
        assert s.query(UserNotification).filter_by(tenant_id=1, recipient_user_id=reader_u.id, category='review').count() == 0

        # 租户 B 收到 task_progress / review / other（且去重后 T-1 与政策失效各仅 1 条）
        ub_notifs = s.query(UserNotification).filter_by(tenant_id=tb_id, recipient_user_id=ub_id).all()
        cats = {n.category for n in ub_notifs}
        assert {'task_progress', 'review', 'other'}.issubset(cats)
        wl_deduped = [n for n in ub_notifs if n.related_type == 'watchlist']
        cal_urgent_deduped = [n for n in ub_notifs if n.related_type == 'calendar' and n.category == 'other']
        assert len(wl_deduped) == 1
        assert len(cal_urgent_deduped) == 1

    # 4) 权限类通知（管理员重置密码 + 自助改密），绝不含密码明文
    hdr = auth_headers(admin_token)
    r_reset = client.post(f'/api/auth/users/{ub_id}/reset-password', headers=hdr, json={'new_password': 'BrandNewPwd1!'})
    assert r_reset.status_code == 200
    with session_factory() as s:
        perm_notifs = s.query(UserNotification).filter_by(tenant_id=tb_id, recipient_user_id=ub_id, category='permission').all()
        assert len(perm_notifs) == 1
        assert 'BrandNewPwd1!' not in perm_notifs[0].content


def test_dictionary_crud_summary_and_user_group_validation(client, session_factory, admin_token, reviewer_token, reader_token, auth_headers):
    adm_hdr = auth_headers(admin_token)
    rdr_hdr = auth_headers(reader_token)
    rev_hdr = auth_headers(reviewer_token)
    tb_id, _, _ = _seed_tenant_b(session_factory)
    tok_b_adm = create_token('admin_b', 'admin', tb_id, token_version=1)
    b_hdr = auth_headers(tok_b_adm)

    # 实时统计
    sum_res = client.get('/api/dictionaries/summary', headers=rdr_hdr)
    assert sum_res.status_code == 200
    assert set(sum_res.json().keys()) == {'regions', 'industries', 'policy_types', 'application_windows'}
    assert sum_res.json()['policy_types'] == 8

    # 非管理员写操作 -> 403
    payload_dept = {'dict_type': 'department', 'code': 'biz_dept', 'label': '商务拓展部', 'sort_order': 10}
    assert client.post('/api/dictionaries', headers=rdr_hdr, json=payload_dept).status_code == 403
    assert client.post('/api/dictionaries', headers=rev_hdr, json=payload_dept).status_code == 403

    # admin 新增部门与职位 + 重复编码 409
    r_dept = client.post('/api/dictionaries', headers=adm_hdr, json=payload_dept)
    assert r_dept.status_code == 200
    dept_id = r_dept.json()['dict_id']
    assert client.post('/api/dictionaries', headers=adm_hdr, json=payload_dept).status_code == 409

    r_pos = client.post('/api/dictionaries', headers=adm_hdr, json={'dict_type': 'position', 'code': 'mgr', 'label': '主管'})
    assert r_pos.status_code == 200

    # 跨租户修改/启停 -> 404
    assert client.put(f'/api/dictionaries/{dept_id}', headers=b_hdr, json={'label': '越权'}).status_code == 404
    assert client.post(f'/api/dictionaries/{dept_id}/toggle', headers=b_hdr).status_code == 404

    # 建号绑定有效字典 -> 成功并回显中文标签
    r_u = client.post('/api/auth/users', headers=adm_hdr, json={
        'username': 'grouped_user',
        'display_name': '分组员工',
        'password': 'ValidPassword8!',
        'role': 'reader',
        'tenant_id': 1,
        'department_code': 'biz_dept',
        'position_code': 'mgr',
    })
    assert r_u.status_code == 200
    assert r_u.json()['department_label'] == '商务拓展部'
    assert r_u.json()['position_label'] == '主管'

    # 跨租户绑定租户1字典 -> 422 invalid_dictionary_code
    r_cross = client.post('/api/auth/users', headers=adm_hdr, json={
        'username': 'cross_group_user',
        'display_name': '越租户',
        'password': 'ValidPassword8!',
        'role': 'reader',
        'tenant_id': tb_id,
        'department_code': 'biz_dept',
    })
    assert r_cross.status_code == 422
    assert r_cross.json()['detail']['code'] == 'invalid_dictionary_code'

    # 停用后禁止新建绑定
    assert client.post(f'/api/dictionaries/{dept_id}/toggle', headers=adm_hdr).json()['enabled'] is False
    r_dis = client.post('/api/auth/users', headers=adm_hdr, json={
        'username': 'disabled_group_user',
        'display_name': '停用分组',
        'password': 'ValidPassword8!',
        'role': 'reader',
        'tenant_id': 1,
        'department_code': 'biz_dept',
    })
    assert r_dis.status_code == 422
    assert r_dis.json()['detail']['code'] == 'invalid_dictionary_code'


def test_global_search_isolation_sorting_and_no_internal_codes(client, session_factory, tmp_path, admin_token, auth_headers):
    tb_id, ub_id, _ = _seed_tenant_b(session_factory)
    tok_b = create_token('user_b', 'reader', tb_id, user_id=ub_id, token_version=1)

    with session_factory() as s:
        _seed_policy_with_clause(
            s, tmp_path, policy_id='POL-SRCH-1', title='专精特新创新补贴',
            status='active', published_at=date(2026, 1, 10),
        )
        _seed_policy_with_clause(
            s, tmp_path, policy_id='POL-SRCH-2', title='北京市专精特新外链通知',
            status='active', content_status='link_only', published_at=date(2026, 6, 15),
        )
        ent_a = Enterprise(tenant_id=1, name='专精智安A公司', profile_status='confirmed', is_active=True)
        ent_a_arch = Enterprise(tenant_id=1, name='专精归档公司', profile_status='draft', is_active=False, archived_at=datetime.now())
        ent_b = Enterprise(tenant_id=tb_id, name='专精保密B公司', profile_status='confirmed', is_active=True)
        s.add_all([ent_a, ent_a_arch, ent_b])
        s.flush()
        s.add(WatchlistItem(tenant_id=1, enterprise_id=ent_a.id, policy_id='POL-SRCH-1', status='evaluating', owner='专精负责A', note='A私有跟进'))
        s.add(QaRecord(tenant_id=1, enterprise_id=ent_a.id, question='专精特新如何申报？', answer='A租户问答内容', refused=False))
        s.commit()

    # 空白 q 返回空态
    empty = client.get('/api/search?q=   ', headers=auth_headers(admin_token)).json()
    assert empty['total'] == 0 and empty['empty_hint']

    # 禁止 tenant_id 查询参数注入
    inj = client.get('/api/search?q=专精&tenant_id=1', headers=auth_headers(tok_b))
    assert inj.status_code == 422
    assert inj.json()['detail']['code'] == 'tenant_id_not_allowed'

    # 租户 A 搜到 4 域且不含归档企业、用户可见区不含内部编码
    res_a = client.get('/api/search?q=专精&sort_by=relevance', headers=auth_headers(admin_token)).json()
    assert res_a['counts']['policy'] == 2
    assert res_a['counts']['watchlist'] == 1
    assert res_a['counts']['qa'] == 1
    assert res_a['counts']['enterprise'] == 1
    all_titles = [it['title'] for it in res_a['items']]
    assert '专精归档公司' not in all_titles
    assert '专精保密B公司' not in all_titles
    for it in res_a['items']:
        assert 'POL-SRCH-' not in it['title']
        assert 'POL-SRCH-' not in it['snippet']
        assert 'POL-SRCH-' not in ''.join(it['tags'])

    # link_only 显式标注
    link_item = [it for it in res_a['items'] if it['title'] == '北京市专精特新外链通知'][0]
    assert link_item['body_status_label'] == '正文待补充（仅外链）'

    # 排序一致性：time_desc vs time_asc
    pol_desc = client.get('/api/search?q=专精&category=policy&sort_by=time_desc', headers=auth_headers(admin_token)).json()['items']
    pol_asc = client.get('/api/search?q=专精&category=policy&sort_by=time_asc', headers=auth_headers(admin_token)).json()['items']
    assert pol_desc[0]['title'] == '北京市专精特新外链通知'
    assert pol_asc[0]['title'] == '专精特新创新补贴'

    # 租户 B 看不到租户 A 的企业/台账/问答
    res_b = client.get('/api/search?q=专精', headers=auth_headers(tok_b)).json()
    assert res_b['counts']['policy'] == 2
    assert res_b['counts']['watchlist'] == 0
    assert res_b['counts']['qa'] == 0
    assert res_b['counts']['enterprise'] == 1
    assert [it['title'] for it in res_b['items'] if it['category'] == 'enterprise'] == ['专精保密B公司']


def test_sqlite_c8_5b_migration_idempotent(tmp_path):
    from sqlalchemy import create_engine, text

    eng = create_engine(f'sqlite:///{(tmp_path / "legacy_b.db").as_posix()}')
    with eng.begin() as conn:
        conn.execute(text('CREATE TABLE tenants (id INTEGER PRIMARY KEY, code VARCHAR(64), name VARCHAR(128))'))
        conn.execute(text(
            'CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(64), display_name VARCHAR(128), '
            'role VARCHAR(16), tenant_id INTEGER, is_active BOOLEAN)'
        ))
    first = migrate(eng)
    assert first['user_notifications_table_created'] is True
    assert first['tenant_dictionaries_table_created'] is True
    assert first['users_department_code_added'] is True
    assert first['users_position_code_added'] is True

    second = migrate(eng)
    assert second['user_notifications_table_created'] is False
    assert second['tenant_dictionaries_table_created'] is False
    assert second['users_department_code_added'] is False
    assert second['users_position_code_added'] is False
    eng.dispose()


def test_c8_5b_hygiene_and_no_static_dictionary_table():
    for rel in (
        'backend/services/notifications.py',
        'backend/services/dictionaries.py',
        'backend/services/search.py',
        'backend/routers/notifications.py',
        'backend/routers/dictionaries.py',
        'backend/routers/search.py',
        'scripts/migrate_c8_5b_notify_dict_search.py',
    ):
        txt = (ROOT / rel).read_text(encoding='utf-8')
        assert 'print(' not in txt, rel
        assert 'DEMO_TENANT' not in txt, rel

    admin_view = ROOT / 'frontend/src/views/AdminSettingsView.vue'
    if admin_view.is_file():
        txt = admin_view.read_text(encoding='utf-8')
        assert 'dictionaryRows' not in txt
        assert '6 项' not in txt and '8 项' not in txt
        assert 'DictionaryPanel' in txt
        auth_ts = (ROOT / 'frontend/src/stores/auth.ts').read_text(encoding='utf-8')
        assert 'useNotificationStore().reset()' in auth_ts
    else:
        bundles = list((ROOT / 'frontend/dist/assets').glob('index-*.js'))
        assert bundles
        js_txt = '\n'.join(p.read_text(encoding='utf-8') for p in bundles)
        assert '核心业务只读字典' in js_txt
        assert '全站联合检索' in js_txt
