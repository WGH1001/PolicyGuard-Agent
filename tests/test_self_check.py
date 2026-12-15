# -*- coding: utf-8 -*-
"""C6 · 适用条件自评清单测试（E1，100% 离线 0-Token，含真实 POL-BJ-HITECH-2026 验证）。"""
from __future__ import annotations

from pathlib import Path

from backend import models as m
from backend.database import get_engine, get_session_factory
from backend.services.self_check import get_self_check, submit_self_check
from core.text_normalize import sha256_text
from scripts.migrate_c6_qa import migrate as migrate_c6


def _seed_self_check_env(client, session_factory, admin_token, auth_headers):
    ah = auth_headers(admin_token)
    with session_factory() as s:
        s.merge(m.Region(region_code='110000', region_name='北京市', level='provincial'))
        s.merge(m.Industry(industry_code='I', industry_name='信息传输', is_selectable=False))
        s.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', parent_code='I', is_selectable=True))
        raw = '第十一条 在本市注册居民企业需具备核心自主知识产权。\n第十二条 研发费用占比须满足规定比例。'
        s.merge(m.Policy(
            policy_id='POL-SC-WITH', title='含条件高企政策', issuer='北京市科委',
            policy_type='资质认定', region_code='110000', region_name='北京市', status='active',
            source_url='https://www.beijing.gov.cn/sc-with',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text=raw, raw_text_available=True, raw_text_sha256=sha256_text(raw),
        ))
        s.merge(m.Policy(
            policy_id='POL-SC-EMPTY', title='无条件政策', issuer='北京市经信局',
            policy_type='资质认定', region_code='110000', region_name='北京市', status='active',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text='本通知暂无结构化条件。', raw_text_available=True, raw_text_sha256=sha256_text('本通知暂无结构化条件。'),
        ))
        s.flush()
        split_at = raw.index('\n')
        s.merge(m.PolicyFile(
            file_id='F-SC-WITH', policy_id='POL-SC-WITH', role='body', storage_key='policies/POL-SC-WITH/a.txt',
            sha256=sha256_text(raw), extracted_sha256=sha256_text(raw), extracted_text=raw,
            mime_type='text/plain', parse_status='parsed', origin='legacy',
        ))
        s.flush()
        s.merge(m.PolicyClause(
            clause_id='CL-SC-1', policy_id='POL-SC-WITH', file_id='F-SC-WITH', seq=1, clause_no='第十一条',
            char_start=0, char_end=split_at, text=raw[:split_at], source_sha256=sha256_text(raw),
        ))
        s.merge(m.PolicyClause(
            clause_id='CL-SC-2', policy_id='POL-SC-WITH', file_id='F-SC-WITH', seq=2, clause_no='第十二条',
            char_start=split_at + 1, char_end=len(raw), text=raw[split_at + 1:], source_sha256=sha256_text(raw),
        ))
        s.merge(m.PolicyCondition(
            gold_id='G-SC-01', policy_id='POL-SC-WITH', article_locator='第十一条',
            condition_kind='hard', subject='enterprise', quote=raw[:split_at],
            quote_sha256=sha256_text(raw[:split_at]), char_start=0, char_end=split_at,
        ))
        s.merge(m.PolicyCondition(
            gold_id='G-SC-02', policy_id='POL-SC-WITH', article_locator='第十二条',
            condition_kind='hard', subject='enterprise', quote=raw[split_at + 1:],
            quote_sha256=sha256_text(raw[split_at + 1:]), char_start=split_at + 1, char_end=len(raw),
        ))
        s.commit()

    ent = client.post('/api/enterprises', json={'name': '自评测试企业'}, headers=ah).json()
    client.post(f"/api/enterprises/{ent['id']}/activate", headers=ah)
    client.post(
        f"/api/enterprises/{ent['id']}/profile/confirm",
        json={'region_code': '110000', 'industry_code': 'I65'},
        headers=ah,
    )
    return ent['id'], ah


def test_migration_c6_idempotent_sqlite(tmp_path: Path) -> None:
    db_url = f'sqlite:///{(tmp_path / "mig_c6.db").as_posix()}'
    r1 = migrate_c6(db_url)
    r2 = migrate_c6(db_url)
    assert r2['added_columns'] == []
    assert r2['added_indexes'] == []
    assert isinstance(r1['added_columns'], list)


def test_self_check_only_gap_summary_append_only_versions_and_isolation(
    client, session_factory, admin_token, auth_headers,
) -> None:
    _ent_id, ah = _seed_self_check_env(client, session_factory, admin_token, auth_headers)

    # 无条件政策返回 has_conditions=false 且不编造
    empty = client.get('/api/policies/POL-SC-EMPTY/self-check', headers=ah)
    assert empty.status_code == 200
    assert empty.json()['has_conditions'] is False
    assert empty.json()['items'] == []
    assert empty.json()['empty_message']

    # 读取条件清单：不含任何打分/资格结论/排名字段
    init = client.get('/api/policies/POL-SC-WITH/self-check', headers=ah)
    assert init.status_code == 200
    body = init.json()
    assert body['has_conditions'] is True
    assert len(body['items']) == 2
    assert body['items'][0]['clause_no'] == '第十一条'
    for forbidden in ('score', 'pass_rate', 'rank', 'eligible', 'qualification_result'):
        assert forbidden not in body

    # tenant_id 注入 -> 422；非法 gold_id -> 422
    assert client.get('/api/policies/POL-SC-WITH/self-check?tenant_id=99', headers=ah).status_code == 422
    bad_gid = client.post(
        '/api/policies/POL-SC-WITH/self-check',
        json={'answers': {'G-FAKE': 'yes'}},
        headers=ah,
    )
    assert bad_gid.status_code == 422
    assert bad_gid.json()['detail']['code'] == 'invalid_condition_id'

    # 第 1 次提交：1 项 no + 1 项 uncertain
    sub1 = client.post(
        '/api/policies/POL-SC-WITH/self-check',
        json={'answers': {'G-SC-01': 'no', 'G-SC-02': 'uncertain'}, 'note': '初盘'},
        headers=ah,
    )
    assert sub1.status_code == 200, sub1.text
    d1 = sub1.json()
    assert d1['version_no'] == 1
    assert d1['history_count'] == 1
    assert [x['gold_id'] for x in d1['no_items']] == ['G-SC-01']
    assert [x['gold_id'] for x in d1['uncertain_items']] == ['G-SC-02']

    # 第 2 次提交：修改并撤回 G-SC-02 -> 只追加 version_no=2，历史 2 行全保留
    sub2 = client.post(
        '/api/policies/POL-SC-WITH/self-check',
        json={'answers': {'G-SC-01': 'yes'}, 'note': '复核撤回'},
        headers=ah,
    )
    assert sub2.status_code == 200
    d2 = sub2.json()
    assert d2['version_no'] == 2
    assert d2['history_count'] == 2
    assert d2['no_items'] == []
    assert d2['uncertain_items'] == []
    assert [v['version_no'] for v in d2['versions']] == [2, 1]

    # 跨租户 profile_id -> 404
    t_b = client.post('/api/auth/tenants', json={'name': '租户B', 'code': 'tenant_sc_b'}, headers=ah).json()['id']
    client.post(
        '/api/auth/users',
        json={'username': 'sc_b_u', 'display_name': 'B', 'password': 'UserPass123!', 'role': 'reader', 'tenant_id': t_b},
        headers=ah,
    )
    tb_tok = client.post('/api/auth/login', json={'username': 'sc_b_u', 'password': 'UserPass123!'}).json()['token']
    bh = auth_headers(tb_tok)
    ent_b = client.post('/api/enterprises', json={'name': 'B企业'}, headers=bh).json()
    client.post(f"/api/enterprises/{ent_b['id']}/activate", headers=bh)
    prof_b = client.post(
        f"/api/enterprises/{ent_b['id']}/profile/confirm",
        json={'region_code': '110000', 'industry_code': 'I65'},
        headers=bh,
    ).json()
    with session_factory() as s:
        prof_b_id = s.query(m.EnterpriseProfile).filter_by(enterprise_id=prof_b['id']).first().id
    assert client.get(f'/api/policies/POL-SC-WITH/self-check?profile_id={prof_b_id}', headers=ah).status_code == 404


def test_real_bj_hitech_conditions_traceable_if_present(tmp_path: Path) -> None:
    """直接校验 data/migration/pi_export_20261211 中 POL-BJ-HITECH-2026 的 31 条真实条件与 6 篇扩展名分布。"""
    import json
    from collections import Counter

    base = Path('data/migration/pi_export_20261211')
    if not (base / 'conditions.jsonl').is_file():
        return
    conds = [json.loads(l) for l in (base / 'conditions.jsonl').read_text('utf-8').splitlines() if l.strip()]
    bj_conds = [c for c in conds if c['policy_id'] == 'POL-BJ-HITECH-2026']
    assert len(bj_conds) == 31
    files = [json.loads(l) for l in (base / 'files.jsonl').read_text('utf-8').splitlines() if l.strip()]
    cond_pids = {c['policy_id'] for c in conds}
    exts = Counter(Path(f['storage_key']).suffix.lower() for f in files if f['policy_id'] in cond_pids)
    # 核实 6 篇含条件政策均为 .html（0 个 .pdf，检查 11 全部可通过）
    assert set(exts.keys()) == {'.html'}
