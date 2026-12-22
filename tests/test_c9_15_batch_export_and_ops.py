# -*- coding: utf-8 -*-
"""C9.15 · 企业有效政策批量导出、建档修复与部署规范对齐测试（100% 离线）。"""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import unquote

from docx import Document

from backend import auth as auth_mod
from backend import models as m
from backend.version import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]
AS_OF = date(2026, 6, 15)


def _seed_dicts(session) -> None:
    session.merge(m.Region(region_code='000000', region_name='全国', level='national'))
    session.merge(m.Region(region_code='110000', region_name='北京市', parent_code='000000', level='provincial'))
    session.merge(m.Industry(industry_code='I', industry_name='信息传输、软件和信息技术服务业', is_selectable=False))
    session.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', parent_code='I', is_selectable=True))


def _create_confirmed_enterprise(client, headers, name: str = '北京双湃智安导出测试有限公司') -> dict:
    ent = client.post(
        '/api/enterprises',
        json={
            'name': name,
            'region_code': '110000',
            'industry_code': 'I65',
            'scale': '中小企业',
            'policy_types': ['资质认定', '财政补贴'],
            'keywords': ['网络安全', '研发创新'],
            'qualifications': ['高新技术企业'],
        },
        headers=headers,
    )
    assert ent.status_code == 201, ent.text
    ent_data = ent.json()
    act = client.post(f"/api/enterprises/{ent_data['id']}/activate", headers=headers)
    assert act.status_code == 200, act.text
    conf = client.post(
        f"/api/enterprises/{ent_data['id']}/profile/confirm",
        json={
            'region_code': '110000',
            'industry_code': 'I65',
            'scale': '中小企业',
            'policy_types': ['资质认定', '财政补贴'],
            'keywords': ['网络安全', '研发创新'],
            'qualifications': ['高新技术企业'],
        },
        headers=headers,
    )
    assert conf.status_code == 200, conf.text
    return conf.json()


def test_export_auth_isolation_and_param_validation(client, session_factory, admin_token, auth_headers):
    ah = auth_headers(admin_token)
    with session_factory() as session:
        _seed_dicts(session)
        session.commit()

    # 1. 未登录 401
    assert client.post('/api/matches/export', json={'format': 'docx'}).status_code == 401

    # 2. query / body 注入 tenant_id -> 422 tenant_id_not_allowed
    q_inj = client.post('/api/matches/export?tenant_id=2', json={'format': 'docx'}, headers=ah)
    assert q_inj.status_code == 422 and q_inj.json()['detail']['code'] == 'tenant_id_not_allowed'

    b_inj = client.post('/api/matches/export', json={'format': 'docx', 'tenant_id': 2}, headers=ah)
    assert b_inj.status_code == 422 and b_inj.json()['detail']['code'] == 'tenant_id_not_allowed'

    # 3. 非 JSON 请求体 -> 415 unsupported_media_type
    non_json = client.post(
        '/api/matches/export',
        content='format=docx',
        headers={**ah, 'Content-Type': 'text/plain'},
    )
    assert non_json.status_code == 415 and non_json.json()['detail']['code'] == 'unsupported_media_type'

    # 4. 非法参数 -> 422
    bad_fmt = client.post('/api/matches/export', json={'format': 'pdf'}, headers=ah)
    assert bad_fmt.status_code == 422 and bad_fmt.json()['detail']['code'] == 'invalid_format'

    bad_tier = client.post('/api/matches/export', json={'format': 'docx', 'tiers': ['super']}, headers=ah)
    assert bad_tier.status_code == 422 and bad_tier.json()['detail']['code'] == 'invalid_tier'

    empty_tier = client.post('/api/matches/export', json={'format': 'docx', 'tiers': []}, headers=ah)
    assert empty_tier.status_code == 422 and empty_tier.json()['detail']['code'] == 'invalid_tier'

    bad_date = client.post('/api/matches/export', json={'format': 'docx', 'as_of': '2026/06/15'}, headers=ah)
    assert bad_date.status_code == 422 and bad_date.json()['detail']['code'] == 'invalid_date'

    # 5. 无激活企业 -> 404 no_active_enterprise
    no_ent = client.post('/api/matches/export', json={'format': 'docx'}, headers=ah)
    assert no_ent.status_code == 404 and no_ent.json()['detail']['code'] == 'no_active_enterprise'

    # 6. 未确认画像 -> 409 profile_not_confirmed
    draft_ent = client.post(
        '/api/enterprises',
        json={'name': '草稿未确认企业', 'region_code': '110000', 'industry_code': 'I65'},
        headers=ah,
    ).json()
    client.post(f"/api/enterprises/{draft_ent['id']}/activate", headers=ah)
    unconf = client.post('/api/matches/export', json={'format': 'docx'}, headers=ah)
    assert unconf.status_code == 409 and unconf.json()['detail']['code'] == 'profile_not_confirmed'

    # 7. 跨租户 profile_id -> 404 enterprise_not_found
    with session_factory() as session:
        t2 = m.Tenant(code='tenant-exp-2', name='租户二')
        session.add(t2)
        session.flush()
        u2 = m.User(
            username='tenant2_reader',
            display_name='租户二测试用户',
            role='reader',
            tenant_id=t2.id,
            password_hash=auth_mod.hash_password('Tenant2Pass9!'),
            is_active=True,
            token_version=1,
        )
        session.add(u2)
        e2 = m.Enterprise(
            tenant_id=t2.id,
            name='租户二企业',
            region_code='110000',
            industry_code='I65',
            profile_status='confirmed',
            is_active=True,
        )
        session.add(e2)
        session.flush()
        session.add(m.EnterpriseProfile(
            tenant_id=t2.id,
            enterprise_id=e2.id,
            region_code='110000',
            industry_code='I65',
            policy_types=['资质认定'],
            keywords=['网络安全'],
        ))
        session.commit()
        other_ent_id = e2.id

    cross = client.post('/api/matches/export', json={'format': 'docx', 'profile_id': other_ent_id}, headers=ah)
    assert cross.status_code == 404 and cross.json()['detail']['code'] == 'enterprise_not_found'


def test_export_strict_applicable_window_and_filters(client, session_factory, admin_token, auth_headers):
    ah = auth_headers(admin_token)
    with session_factory() as session:
        _seed_dicts(session)
        policies = [
            # 1. 现行有效窗口内（强相关）
            m.Policy(
                policy_id='POL-EXP-ACTIVE',
                title='北京市高新技术企业专项扶持通知',
                issuer='北京市科委',
                document_no='京科发〔2026〕10号',
                region_code='110000',
                region_name='北京市',
                policy_type='资质认定',
                source_url='https://kw.beijing.gov.cn/p-active',
                status='active',
                effective_from=date(2026, 1, 1),
                effective_to=date(2027, 12, 31),
                deadline=date(2026, 9, 30),
                raw_text='支持北京软件与网络安全企业申报高新技术企业认定与研发创新补贴。',
                raw_text_available=True,
                content_status='full_text',
                auto_interpretation_enabled=True,
            ),
            # 2. 现行有效仅外链（强/可能相关）
            m.Policy(
                policy_id='POL-EXP-LINK',
                title='北京市软件产业外链财政补贴指引',
                issuer='北京市经信局',
                document_no='京经信〔2026〕22号',
                region_code='110000',
                region_name='北京市',
                policy_type='财政补贴',
                source_url='https://jxj.beijing.gov.cn/p-link',
                status='active',
                effective_from=date(2026, 1, 1),
                effective_to=date(2026, 12, 31),
                deadline=None,
                raw_text=None,
                raw_text_available=False,
                content_status='link_only',
                body_status_label='正文待补充（仅外链）',
                auto_interpretation_enabled=False,
            ),
            # 3. 现行有效但较低相关（缺行业且政策类型不匹配 -> <0.40）
            m.Policy(
                policy_id='POL-EXP-LOW',
                title='全国通用园区交流活动通知',
                issuer='某部委办公厅',
                document_no='通办〔2026〕3号',
                region_code='000000',
                region_name='全国',
                policy_type='其他类型',
                source_url='https://example.gov.cn/p-low',
                status='active',
                effective_from=date(2026, 1, 1),
                effective_to=date(2026, 12, 31),
                deadline=None,
                raw_text='面向各行业开展通用交流活动。',
                raw_text_available=True,
                content_status='full_text',
                auto_interpretation_enabled=True,
            ),
            # 4. 已过 deadline
            m.Policy(
                policy_id='POL-EXP-DEADLINE',
                title='已截止申报的软件补助通知',
                issuer='北京市科委',
                region_code='110000',
                region_name='北京市',
                policy_type='财政补贴',
                status='active',
                effective_from=date(2026, 1, 1),
                effective_to=date(2026, 12, 31),
                deadline=date(2026, 5, 1),
                raw_text='支持网络安全软件研发。',
                raw_text_available=True,
                content_status='full_text',
                auto_interpretation_enabled=True,
            ),
            # 5. 已过 effective_to
            m.Policy(
                policy_id='POL-EXP-EXPIRED',
                title='已过有效期的旧软件扶持办法',
                issuer='北京市科委',
                region_code='110000',
                region_name='北京市',
                policy_type='资质认定',
                status='active',
                effective_from=date(2024, 1, 1),
                effective_to=date(2026, 4, 30),
                deadline=None,
                raw_text='支持网络安全企业发展。',
                raw_text_available=True,
                content_status='full_text',
                auto_interpretation_enabled=True,
            ),
            # 6. 未来未生效 effective_from
            m.Policy(
                policy_id='POL-EXP-FUTURE',
                title='尚未生效的未来软件扶持计划',
                issuer='北京市科委',
                region_code='110000',
                region_name='北京市',
                policy_type='资质认定',
                status='active',
                effective_from=date(2026, 10, 1),
                effective_to=date(2027, 12, 31),
                deadline=date(2026, 12, 1),
                raw_text='支持网络安全企业发展。',
                raw_text_available=True,
                content_status='full_text',
                auto_interpretation_enabled=True,
            ),
            # 7. status='closed'
            m.Policy(
                policy_id='POL-EXP-CLOSED',
                title='已关闭批次的高企申报通知',
                issuer='北京市科委',
                region_code='110000',
                region_name='北京市',
                policy_type='资质认定',
                status='closed',
                effective_from=date(2026, 1, 1),
                effective_to=date(2027, 12, 31),
                deadline=date(2026, 11, 1),
                raw_text='支持网络安全企业发展。',
                raw_text_available=True,
                content_status='full_text',
                auto_interpretation_enabled=True,
            ),
            # 8. status='revoked'
            m.Policy(
                policy_id='POL-EXP-REVOKED',
                title='已废止的软件专项资金办法',
                issuer='北京市财政局',
                region_code='110000',
                region_name='北京市',
                policy_type='财政补贴',
                status='revoked',
                effective_from=date(2026, 1, 1),
                effective_to=date(2027, 12, 31),
                deadline=date(2026, 11, 1),
                raw_text='支持网络安全企业发展。',
                raw_text_available=True,
                content_status='full_text',
                auto_interpretation_enabled=True,
            ),
        ]
        for p in policies:
            session.merge(p)
        for pid in (
            'POL-EXP-ACTIVE', 'POL-EXP-LINK', 'POL-EXP-DEADLINE',
            'POL-EXP-EXPIRED', 'POL-EXP-FUTURE', 'POL-EXP-CLOSED', 'POL-EXP-REVOKED',
        ):
            session.merge(m.PolicyIndustry(policy_id=pid, industry_code='I65', industry_name='软件和信息技术服务业'))
        session.commit()

    _create_confirmed_enterprise(client, ah)

    # 默认 applicable_only=True & tiers=['strong','possible'] -> 严格仅包含 ACTIVE 与 LINK（2 篇）
    resp_csv = client.post(
        '/api/matches/export',
        json={'format': 'csv', 'as_of': AS_OF.isoformat()},
        headers=ah,
    )
    assert resp_csv.status_code == 200, resp_csv.text
    assert resp_csv.headers.get('x-export-count') == '2'
    csv_text = resp_csv.content.decode('utf-8-sig')
    assert '北京市高新技术企业专项扶持通知' in csv_text
    assert '北京市软件产业外链财政补贴指引' in csv_text
    assert '正文待补充（仅外链）' in csv_text
    for excluded_title in (
        '全国通用园区交流活动通知',
        '已截止申报的软件补助通知',
        '已过有效期的旧软件扶持办法',
        '尚未生效的未来软件扶持计划',
        '已关闭批次的高企申报通知',
        '已废止的软件专项资金办法',
    ):
        assert excluded_title not in csv_text

    # 追加 low 档位 -> 纳入 POL-EXP-LOW（共 3 篇），但仍剔除 5 类不可申请项
    resp_low = client.post(
        '/api/matches/export',
        json={'format': 'csv', 'as_of': AS_OF.isoformat(), 'tiers': ['strong', 'possible', 'low']},
        headers=ah,
    )
    assert resp_low.status_code == 200
    assert resp_low.headers.get('x-export-count') == '3'
    assert '全国通用园区交流活动通知' in resp_low.content.decode('utf-8-sig')

    # policy_ids 精确勾选 -> 仅导出 1 篇
    resp_pick = client.post(
        '/api/matches/export',
        json={'format': 'docx', 'as_of': AS_OF.isoformat(), 'policy_ids': ['POL-EXP-ACTIVE']},
        headers=ah,
    )
    assert resp_pick.status_code == 200
    assert resp_pick.headers.get('x-export-count') == '1'

    # 筛选为空 -> 409 no_exportable_policies
    resp_empty = client.post(
        '/api/matches/export',
        json={'format': 'docx', 'as_of': AS_OF.isoformat(), 'keyword': '不存在的绝对生僻关键词XYZ'},
        headers=ah,
    )
    assert resp_empty.status_code == 409
    assert resp_empty.json()['detail']['code'] == 'no_exportable_policies'


def test_export_docx_csv_security_no_leak_rfc5987_and_audit(client, session_factory, admin_token, auth_headers):
    ah = auth_headers(admin_token)
    with session_factory() as session:
        _seed_dicts(session)
        session.merge(m.Policy(
            policy_id='POL-SEC-PUB',
            title='=CMD|北京软件创新扶持政策',
            issuer='+北京市经信局',
            document_no='-京经信〔2026〕88号',
            region_code='110000',
            region_name='北京市',
            policy_type='资质认定',
            source_url='https://jxj.beijing.gov.cn/sec-pub',
            status='active',
            effective_from=date(2026, 1, 1),
            effective_to=date(2027, 12, 31),
            deadline=date(2026, 8, 31),
            raw_text='支持北京软件与网络安全企业开展研发创新。',
            raw_text_available=True,
            content_status='full_text',
            auto_interpretation_enabled=True,
        ))
        session.merge(m.Policy(
            policy_id='POL-SEC-DRAFT',
            title='@SUM(1,2)北京高企补贴政策',
            issuer='北京市科委',
            document_no='京科〔2026〕99号',
            region_code='110000',
            region_name='北京市',
            policy_type='财政补贴',
            source_url='javascript:alert(1)',
            status='active',
            effective_from=date(2026, 1, 1),
            effective_to=date(2027, 12, 31),
            deadline=None,
            raw_text='支持北京软件和网络安全企业研发补贴。',
            raw_text_available=True,
            content_status='full_text',
            auto_interpretation_enabled=True,
        ))
        session.merge(m.PolicyIndustry(policy_id='POL-SEC-PUB', industry_code='I65', industry_name='软件和信息技术服务业'))
        session.merge(m.PolicyIndustry(policy_id='POL-SEC-DRAFT', industry_code='I65', industry_name='软件和信息技术服务业'))
        session.merge(m.PolicyCondition(
            gold_id='GOLD-SEC-1',
            policy_id='POL-SEC-PUB',
            quote='申报企业须近三年研发费用占比不低于5%。',
            quote_sha256='0' * 64,
        ))
        session.commit()

    ent = _create_confirmed_enterprise(client, ah, name='北京/双湃:智安*科技?<>|')

    with session_factory() as session:
        tid = session.query(m.Enterprise.tenant_id).filter_by(id=ent['id']).scalar()
        # 已发布当前解读（应透出正文，不透出 model/review_code）
        session.add(m.PolicyInterpretation(
            tenant_id=tid,
            enterprise_id=ent['id'],
            policy_id='POL-SEC-PUB',
            policy_version='v1',
            status='published',
            is_current=True,
            sections=[
                {'section': '一句话结论', 'content': '已核验发布结论：重点支持北京网络安全软件研发。', 'citations': []},
                {'section': '下一步建议', 'content': '准备近三年研发投入归集资料并关注窗口。', 'citations': []},
            ],
            review_code='REV-SECRET-PUBLISHED',
            model_env='prod',
            model_name='DeepSeek-V4.1-Flash-1214',
            published_at=datetime.now(),
        ))
        # 待复核草稿解读（严禁透出！）
        session.add(m.PolicyInterpretation(
            tenant_id=tid,
            enterprise_id=ent['id'],
            policy_id='POL-SEC-DRAFT',
            policy_version='v1',
            status='pending_review',
            is_current=True,
            sections=[
                {'section': '一句话结论', 'content': 'UNPUBLISHED_PENDING_DRAFT_SECRET', 'citations': []},
            ],
            review_code='REV-SECRET-PENDING',
            model_env='prod',
            model_name='DeepSeek-V4.1-Flash-1214',
        ))
        session.commit()

    # 1. Word (.docx) 校验
    docx_resp = client.post(
        '/api/matches/export',
        json={'format': 'docx', 'as_of': AS_OF.isoformat()},
        headers=ah,
    )
    assert docx_resp.status_code == 200, docx_resp.text
    assert docx_resp.headers.get('x-export-count') == '2'
    assert docx_resp.headers.get('cache-control') == 'no-store'

    cd = docx_resp.headers.get('content-disposition', '')
    assert 'filename="policy_matches_2026-06-15.docx"' in cd
    m_utf8 = re.search(r"filename\*=UTF-8''([^;]+)", cd)
    assert m_utf8 is not None
    decoded_name = unquote(m_utf8.group(1))
    assert decoded_name.startswith('有效可申报政策汇总_') and decoded_name.endswith('.docx')
    for bad_ch in ('/', '\\', ':', '*', '?', '"', '<', '>', '|'):
        assert bad_ch not in decoded_name

    doc = Document(io.BytesIO(docx_resp.content))
    all_text_parts = [p.text for p in doc.paragraphs]
    assert len(doc.tables) >= 1
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                all_text_parts.append(cell.text)
    full_docx_text = '\n'.join(all_text_parts)

    assert '企业有效可申报政策汇总报告' in full_docx_text
    assert '不构成申报资格认定' in full_docx_text
    assert '已核验发布结论：重点支持北京网络安全软件研发。' in full_docx_text
    assert '申报企业须近三年研发费用占比不低于5%。' in full_docx_text
    assert 'https://jxj.beijing.gov.cn/sec-pub' in full_docx_text
    for forbidden in (
        'UNPUBLISHED_PENDING_DRAFT_SECRET',
        'POL-SEC-PUB',
        'POL-SEC-DRAFT',
        'REV-SECRET-PUBLISHED',
        'REV-SECRET-PENDING',
        'DeepSeek-V4.1-Flash-1214',
        'javascript:alert(1)',
        '110000',
        'I65',
    ):
        assert forbidden not in full_docx_text, f'leaked forbidden token in docx: {forbidden}'

    # 2. CSV (.csv) 校验（UTF-8 BOM + 公式注入防御 + 零泄密）
    csv_resp = client.post(
        '/api/matches/export',
        json={'format': 'csv', 'as_of': AS_OF.isoformat()},
        headers=ah,
    )
    assert csv_resp.status_code == 200, csv_resp.text
    assert csv_resp.content.startswith(b'\xef\xbb\xbf')
    assert b'\r\n' in csv_resp.content

    decoded_csv = csv_resp.content.decode('utf-8-sig')
    rows = list(csv.reader(io.StringIO(decoded_csv)))
    assert len(rows) == 3  # 1 header + 2 policies
    assert rows[0][0] == '序号' and rows[0][-1] == '免责说明' and len(rows[0]) == 19

    data_rows = rows[1:]
    titles = [r[1] for r in data_rows]
    issuers = [r[2] for r in data_rows]
    doc_nos = [r[3] for r in data_rows]
    assert any(t.startswith('\t=CMD|') for t in titles)
    assert any(t.startswith('\t@SUM(1,2)') for t in titles)
    assert any(i.startswith('\t+北京市经信局') for i in issuers)
    assert any(d.startswith('\t-京经信') for d in doc_nos)

    for forbidden in (
        'UNPUBLISHED_PENDING_DRAFT_SECRET',
        'POL-SEC-PUB',
        'POL-SEC-DRAFT',
        'REV-SECRET-PUBLISHED',
        'DeepSeek-V4.1-Flash-1214',
        'javascript:alert(1)',
    ):
        assert forbidden not in decoded_csv, f'leaked forbidden token in csv: {forbidden}'

    # 3. AuditLog 审计记录校验
    with session_factory() as session:
        logs = (
            session.query(m.AuditLog)
            .filter(m.AuditLog.action == 'matches_batch_export')
            .order_by(m.AuditLog.id.asc())
            .all()
        )
        assert len(logs) >= 2
        assert any('format=docx' in (lg.detail or '') and 'count=2' in (lg.detail or '') for lg in logs)
        assert any('format=csv' in (lg.detail or '') and 'count=2' in (lg.detail or '') for lg in logs)


def test_frontend_source_guards_and_anchors():
    ent_path = ROOT / 'frontend/src/views/EnterprisesView.vue'
    if ent_path.is_file():
        ent_txt = ent_path.read_text(encoding='utf-8')
        assert re.search(r'@click="openSmartIntake"', ent_txt) is None
        assert '@click="openSmartIntake()"' in ent_txt
        assert "typeof prefillName === 'string'" in ent_txt
        assert 'intakeUsedIntro' in ent_txt
        assert '基于用户粘贴的公开简介 / 官网摘要抽取' in ent_txt
        assert '命中本租户已有企业档案草稿' in ent_txt
        assert '未提供公开简介，仅按企业名称推断' in ent_txt

    matches_path = ROOT / 'frontend/src/views/MatchesView.vue'
    if matches_path.is_file():
        matches_txt = matches_path.read_text(encoding='utf-8')
        assert '批量导出有效政策' in matches_txt
        assert 'matchApi.exportBatch' in matches_txt
        assert '.docx' in matches_txt and '.csv' in matches_txt
        assert 'el-checkbox-group' not in matches_txt

    handout_path = ROOT / 'frontend/src/views/HandoutView.vue'
    if handout_path.is_file():
        handout_txt = handout_path.read_text(encoding='utf-8')
        assert 'no-print' in handout_txt
        assert '/matches' in handout_txt
        assert '前往批量导出' in handout_txt
        # 严格保护 test_c9_7a 全部 4 个既有源码锚点
        assert 'dedupedCitations' in handout_txt
        assert 'rgba(15, 23, 42, 0.035)' in handout_txt
        assert 'top: 108px;' in handout_txt
        assert 'grid-template-columns: repeat(3, minmax(0, 1fr))' in handout_txt

    dl_path = ROOT / 'frontend/src/api/download.ts'
    if dl_path.is_file():
        dl_txt = dl_path.read_text(encoding='utf-8')
        assert 'extractDetailMessage' in dl_txt or 'obj.message' in dl_txt
        assert 'extractBlobErrorDetail' in dl_txt


def test_deploy_alignment_gitignore_and_version_discipline():
    # 1. 版本号保持 1.0.0 不递增
    assert APP_VERSION == '1.0.0'
    pkg_path = ROOT / 'frontend/package.json'
    if pkg_path.is_file():
        pkg = json.loads(pkg_path.read_text(encoding='utf-8'))
        assert pkg['version'] == '1.0.0'

    # 2. 部署模板与 Compose 校准 1.0.0，零残留 0.1.0
    for rel in ('docker-compose.yml', 'docker-compose.prod.yml', '.env.example', 'deploy/.env.prod.example'):
        p = ROOT / rel
        if not p.is_file():
            continue
        txt = p.read_text(encoding='utf-8')
        assert '0.1.0' not in txt, f'{rel} still contains 0.1.0'
        assert '1.0.0' in txt, f'{rel} missing 1.0.0'

    # 3. docker-compose.yml redis 持久化挂载 ./data/redis-data:/data + appendonly
    dc_path = ROOT / 'docker-compose.yml'
    if dc_path.is_file():
        dc_txt = dc_path.read_text(encoding='utf-8')
        assert '\n  redis:' in dc_txt
        redis_block = dc_txt.split('\n  redis:', 1)[1].split('\n  nginx:', 1)[0]
        assert 'appendonly' in redis_block
        assert './data/redis-data:/data' in redis_block

    # 4. .gitignore 忽略 data/redis-data/
    gi_path = ROOT / '.gitignore'
    if gi_path.is_file():
        assert 'data/redis-data/' in gi_path.read_text(encoding='utf-8')

    # 5. deploy/install.sh LF + bash -n + mkdir + /api/health 版本核验
    inst_path = ROOT / 'deploy/install.sh'
    if inst_path.is_file():
        raw = inst_path.read_bytes()
        assert not raw.startswith(b'\xef\xbb\xbf')
        assert b'\r\n' not in raw
        inst_txt = raw.decode('utf-8')
        assert 'mkdir -p data/pgdata data/redis-data data/storage' in inst_txt
        assert '/api/health' in inst_txt
        assert 'EXPECTED_VERSION' in inst_txt
        bash_bin = shutil.which('bash')
        if bash_bin:
            proc = subprocess.run([bash_bin, '-n', str(inst_path)], capture_output=True, text=True)
            assert proc.returncode == 0, proc.stderr

    # 6. AGENTS.md 固化版本纪律 & 库模块静默卫生
    agents_path = ROOT / 'AGENTS.md'
    if agents_path.is_file():
        agents_txt = agents_path.read_text(encoding='utf-8')
        assert '不递增版本号' in agents_txt

    svc_txt = (ROOT / 'backend/services/match_export.py').read_text(encoding='utf-8')
    assert 'print(' not in svc_txt
    assert 'DEMO_TENANT' not in svc_txt
