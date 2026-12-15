# -*- coding: utf-8 -*-
"""D1 · 北京/国家 2026–2027 增量政策包离线测试（100% 离线 fixture，不发外网请求）。"""
from __future__ import annotations

from datetime import date
import io
import json
import logging
from pathlib import Path

from docx import Document
import httpx
import pytest
import yaml

from backend import models as m
from backend.database import create_schema, get_engine, get_session_factory
from backend.services.dictionary import ALLOWED_POLICY_TYPES
from backend.services.enterprise import ensure_demo_enterprise
from backend.services.matching import query_matches
from scripts.fetch_beijing_2027 import (
    build_beijing_2027_batch,
    check_fake_ip,
    is_gov_url_allowed,
)
from scripts.import_beijing_2027 import import_package, load_package, verify_package


def _make_docx_bytes(paragraphs: list[str]) -> bytes:
    doc = Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _create_offline_fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    offline_dir = tmp_path / 'offline_raw'
    out_dir = tmp_path / 'pkg'
    offline_dir.mkdir(parents=True)

    html_body = (
        '<html><head><title>北京市人工智能与网络安全研发创新扶持办法_政策文件-首都之窗</title></head>'
        '<body>'
        '<p>[发布日期] 2026-10-15</p>'
        '<p>第一条 为支持北京市软件和信息技术服务业企业开展网络安全、数据安全与人工智能核心技术攻关，特制定本办法。</p>'
        '<p>第二条 支持重点研发项目申报，对符合条件的软件企业给予资金支持，有效期至2027年12月31日。</p>'
        '<p>第三条 申报单位须为在北京市依法注册经营的企业，申报材料应当真实、完整、准确，严禁弄虚作假。</p>'
        '</body></html>'
    )
    (offline_dir / 'POL-T-001.html').write_text(html_body, encoding='utf-8')

    docx_bytes = _make_docx_bytes([
        '关于开展软件企业研发费用加计扣除政策辅导的通知',
        '第一条 适用对象涵盖全国范围内开展研发活动的软件和信息技术服务业企业，重点聚焦人工智能与数据安全领域。',
        '第二条 本政策自发布之日起长期有效，企业可按国家税务总局现行规定享受研发费用税前加计扣除优惠。',
        '第三条 各省级主管部门应当加强政策宣传与辅导，做好合规留存资料指引工作，确保优惠政策应享尽享。',
    ])
    (offline_dir / 'POL-T-002.docx').write_bytes(docx_bytes)

    txt_body = (
        '北京市知识产权局 （失效）关于开展2025年质押融资专项资金申报的通知\n'
        '第一条 本通知用于支持北京市软件与网络安全企业开展知识产权质押融资业务。\n'
        '第二条 申报时间为2025年4月14日至2025年5月30日，逾期不再受理，目前本批次通知已失效。\n'
        '第三条 请各区主管部门做好项目核查与资金管理工作，确保财政资金使用规范透明。\n'
    )
    (offline_dir / 'POL-T-003.txt').write_text(txt_body, encoding='utf-8')

    cfg = {
        'package_id': 'beijing_2027_batch',
        'allowed_domain_suffixes': ['.gov.cn'],
        'offline_dir': str(offline_dir),
        'output_dir': str(out_dir),
        'sources': [
            {
                'policy_id': 'POL-T-001',
                'source_id': 'SRC-T-001',
                'source_name': '首都之窗测试源',
                'direction': '人工智能+软件',
                'title': '北京市人工智能与网络安全研发创新扶持办法',
                'issuer': '北京市经济和信息化局',
                'region_code': '110000',
                'policy_type': '研发创新',
                'industries': ['I65', 'I64'],
                'url': 'https://www.beijing.gov.cn/zhengce/test001.html',
                'effective_to': '2027-12-31',
                'status': 'active',
            },
            {
                'policy_id': 'POL-T-002',
                'source_id': 'SRC-T-002',
                'source_name': '国家税务总局测试源',
                'direction': '税收优惠',
                'title': '软件企业研发费用加计扣除政策辅导通知',
                'issuer': '国家税务总局',
                'region_code': '000000',
                'policy_type': '税收优惠',
                'industries': ['I65', 'M73'],
                'url': 'https://www.chinatax.gov.cn/test002.docx',
                'status': 'active',
            },
            {
                'policy_id': 'POL-T-003',
                'source_id': 'SRC-T-003',
                'source_name': '北京市知识产权局测试源',
                'direction': '融资',
                'title': '北京市知识产权局 （失效）关于开展2025年质押融资专项资金申报的通知',
                'issuer': '北京市知识产权局',
                'region_code': '110000',
                'policy_type': '融资支持',
                'industries': ['I65'],
                'url': 'https://zscqj.beijing.gov.cn/test003.txt',
                'open_at': '2025-04-14',
                'deadline': '2025-05-30',
                'status': 'active',  # 验证自动识别“（失效）”改为 closed
            },
        ],
    }
    cfg_path = tmp_path / 'sources.yaml'
    cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding='utf-8')
    return cfg_path, offline_dir, out_dir


def test_gov_url_whitelist_and_non_gov_rejection() -> None:
    assert is_gov_url_allowed('https://www.beijing.gov.cn/zhengce/a.html')
    assert is_gov_url_allowed('http://banshi.beijing.gov.cn/task/1')
    assert is_gov_url_allowed('https://www.cac.gov.cn/2024-09/30/c_1.htm')
    assert not is_gov_url_allowed('https://www.chacewang.com/policy/123')
    assert not is_gov_url_allowed('https://evil-gov.cn.attacker.example/x')
    assert not is_gov_url_allowed('ftp://www.beijing.gov.cn/file.pdf')
    assert not is_gov_url_allowed('https://mp.weixin.qq.com/s/abc')


def test_fake_ip_warning_logged_on_198_18(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr('scripts.fetch_beijing_2027.socket.gethostbyname', lambda host: '198.18.1.42')
    ip, is_fake = check_fake_ip('www.beijing.gov.cn')
    assert ip == '198.18.1.42'
    assert is_fake is True

    offline_dir = tmp_path / 'offline_raw'
    out_dir = tmp_path / 'pkg'
    cfg_path = tmp_path / 'sources.yaml'
    cfg = {
        'package_id': 'beijing_2027_batch',
        'allowed_domain_suffixes': ['.gov.cn'],
        'offline_dir': str(offline_dir),
        'output_dir': str(out_dir),
        'sources': [{
            'policy_id': 'POL-F-001',
            'source_id': 'SRC-F-001',
            'direction': '资质认定',
            'title': '测试FakeIP拦截告警',
            'region_code': '110000',
            'policy_type': '资质认定',
            'industries': ['I65'],
            'url': 'https://www.beijing.gov.cn/test-fake-ip.html',
            'status': 'active',
        }],
    }
    cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding='utf-8')

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text='Forbidden', request=request)

    with caplog.at_level(logging.WARNING, logger='fetch_beijing_2027'):
        with httpx.Client(transport=httpx.MockTransport(_handler), trust_env=False) as client:
            report = build_beijing_2027_batch(
                cfg_path, output_dir=out_dir, offline_dir=offline_dir, http_client=client,
            )

    assert report['failed_count'] == 1
    fail = report['failed'][0]
    assert fail['reason'] == 'http_403'
    assert fail['fake_ip_detected'] is True
    assert fail['detected_ip'] == '198.18.1.42'
    assert any('198.18.0.0/15' in rec.message and 'fake-ip-filter' in rec.message for rec in caplog.records)


def test_offline_build_verify_tamper_and_idempotent_import_with_c4_match(tmp_path: Path) -> None:
    cfg_path, offline_dir, out_dir = _create_offline_fixture(tmp_path)
    report = build_beijing_2027_batch(cfg_path, output_dir=out_dir, offline_dir=offline_dir, offline_only=True)
    assert report['succeeded_count'] == 3
    assert report['failed_count'] == 0

    ver = verify_package(out_dir)
    assert ver['ok'] is True, ver['problems']
    assert ver['counts']['policies'] == 3
    assert ver['counts']['files'] == 3
    assert ver['counts']['application_windows'] == 1

    # 校验自动识别“（失效）”→ closed 与字典对齐
    pkg = load_package(out_dir)
    by_id = {p['policy_id']: p for p in pkg.policies}
    assert by_id['POL-T-001']['status'] == 'active'
    assert by_id['POL-T-002']['status'] == 'active'
    assert by_id['POL-T-003']['status'] == 'closed'
    for p in pkg.policies:
        assert p['region_code'] in {'000000', '110000'}
        assert p['policy_type'] in ALLOWED_POLICY_TYPES
        assert p['content_status'] == 'full_text'
        assert p['auto_interpretation_enabled'] is True
    for f_row in pkg.files:
        assert f_row['extracted_sha256'] == f_row['sha256']

    # 幂等导入到独立 SQLite 库（含模拟既有基线政策，验证不被修改）
    db_path = tmp_path / 'test_bj27.db'
    engine = get_engine(f'sqlite:///{db_path}')
    create_schema(engine)
    SessionLocal = get_session_factory(engine)
    with SessionLocal() as session:
        session.add(m.Tenant(id=1, code='test-tenant', name='测试租户'))
        session.add(m.Region(region_code='000000', region_name='全国', parent_code=None, level='national'))
        session.add(m.Region(region_code='110000', region_name='北京市', parent_code='000000', level='provincial'))
        session.add(m.Region(region_code='210000', region_name='辽宁省', parent_code='000000', level='provincial'))
        session.add(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业'))
        session.add(m.Industry(industry_code='I64', industry_name='互联网和相关服务'))
        session.add(m.Industry(industry_code='M73', industry_name='研究和试验发展'))
        session.flush()
        session.add(m.Policy(
            policy_id='POL-BASELINE-KEEP',
            title='基线政策不应被增量导入覆盖',
            policy_type='资质认定',
            region_code='210000',
            status='active',
            origin='pi_export_20261211',
            content_status='full_text',
            raw_text='基线原文内容',
            raw_text_available=True,
        ))
        session.commit()

        c1 = import_package(session, pkg)
        session.commit()
        c2 = import_package(session, pkg)
        session.commit()
        assert c1 == c2

        assert session.query(m.Policy).count() == 4
        assert session.get(m.Policy, 'POL-BASELINE-KEEP') is not None
        assert session.query(m.PolicyFile).count() == 3
        assert session.query(m.PolicyClause).count() == len(pkg.clauses)
        assert session.query(m.ApplicationWindow).count() == 1
        batch = session.get(m.ImportBatch, 'beijing_2027_batch')
        assert batch is not None and batch.verify_ok is True

        # 验证 DB 内条款精确切片与 SHA
        files_map = {f.file_id: f for f in session.query(m.PolicyFile).all()}
        for cl in session.query(m.PolicyClause).all():
            f = files_map[cl.file_id]
            assert f.sha256 == f.extracted_sha256
            assert cl.source_sha256 == f.sha256
            assert f.extracted_text[cl.char_start:cl.char_end] == cl.text

        # 验证「北京双湃智安」在 C4 匹配雷达可稳定命中当期强相关政策
        ensure_demo_enterprise(session, 1)
        prof = session.query(m.EnterpriseProfile).filter(m.EnterpriseProfile.tenant_id == 1).first()
        assert prof is not None
        prof.profile_status = 'confirmed'
        prof.policy_types = ['研发创新', '税收优惠', '融资支持']
        session.commit()

        res = query_matches(session, 1, profile_id=prof.id, as_of=date(2026, 12, 14), include_closed=False)
        assert res['elapsed_ms'] < 200
        strong_ids = {it['policy_id'] for it in res['items'] if it['relevance'] == 'strong'}
        assert {'POL-T-001', 'POL-T-002'}.issubset(strong_ids)
        assert res['counts']['closed_excluded'] >= 1  # POL-T-003 失效被诚实排除

    # 验证篡改条款文本会被 verify_package 拦截
    clauses_path = out_dir / 'clauses.jsonl'
    rows = [json.loads(line) for line in clauses_path.read_text(encoding='utf-8').splitlines() if line.strip()]
    rows[0]['text'] = '篡改后的文本'
    clauses_path.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows) + '\n', encoding='utf-8')
    bad_ver = verify_package(out_dir)
    assert bad_ver['ok'] is False
    assert bad_ver['problems']
