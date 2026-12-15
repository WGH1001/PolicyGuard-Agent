# -*- coding: utf-8 -*-
"""C8 · 一页纸 A4 速递、ISO/IEC 18004 QR SVG 往返校验与登录双锁离线测试。"""
from __future__ import annotations

import base64
from pathlib import Path

import pytest

from backend import models as m
from backend.main import create_app
from core.handout import (
    _EC_L_SPECS,
    _GF_EXP,
    _REMAINDER_BITS,
    _build_base_matrix,
    _format_info_bits,
    _gf_mul,
    _mask_bit,
    _version_info_bits,
    encode_qr_matrix,
    generate_qr_svg_data_uri,
)
from fastapi.testclient import TestClient


def _gf_poly_eval(poly: list[int], x: int) -> int:
    acc = 0
    for coef in poly:
        acc = _gf_mul(acc, x) ^ coef
    return acc


def _independent_qr_decode_byte_l(version: int, mat: list[list[int]]) -> bytes:
    """独立校验 QR 矩阵：检查 format/version BCH、反掩码、逆交织、RS 伴随式为 0 并还原原文。"""
    size = 17 + 4 * version
    assert len(mat) == size and all(len(r) == size for r in mat)

    # 读取 Copy 1 Format Info 并反掩码
    tl_coords = (
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5),
        (8, 7), (8, 8), (7, 8),
        (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    )
    fmt_raw = 0
    for r, c in tl_coords:
        fmt_raw = (fmt_raw << 1) | mat[r][c]
    # Verify Copy 2 matches Copy 1
    fmt_c2 = 0
    for i in range(7):
        fmt_c2 = (fmt_c2 << 1) | mat[size - 1 - i][8]
    for i in range(8):
        fmt_c2 = (fmt_c2 << 1) | mat[8][size - 8 + i]
    assert fmt_raw == fmt_c2

    unmasked_fmt = fmt_raw ^ 0x5412
    ec_bits = (unmasked_fmt >> 13) & 0b11
    mask_id = (unmasked_fmt >> 10) & 0b111
    assert ec_bits == 0b01  # Level L

    # V7–V10 校验双份 18-bit BCH 版本信息
    if version >= 7:
        expected_vinfo = _version_info_bits(version)
        bl_bits = 0
        tr_bits = 0
        for i in range(6):
            for j in range(3):
                shift = i * 3 + j
                bl_bits |= mat[size - 11 + j][i] << shift
                tr_bits |= mat[i][size - 11 + j] << shift
        assert bl_bits == expected_vinfo
        assert tr_bits == expected_vinfo

    # 用独立保留区掩码按标准之字形读取数据位
    _, reserved = _build_base_matrix(version)
    bits: list[int] = []
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not reserved[r][c]:
                    v = mat[r][c]
                    if _mask_bit(mask_id, r, c):
                        v ^= 1
                    bits.append(v)
        col -= 2
        upward = not upward

    ec_len, g1b, g1d, g2b, g2d = _EC_L_SPECS[version]
    total_cw = g1b * (g1d + ec_len) + g2b * (g2d + ec_len)
    assert len(bits) == total_cw * 8 + _REMAINDER_BITS[version], f'V{version} bit capacity mismatch'

    codewords = []
    for i in range(total_cw):
        val = 0
        for b in bits[i * 8:(i + 1) * 8]:
            val = (val << 1) | b
        codewords.append(val)

    # 逆交织还原各数据块与 EC 块，校验 RS 伴随式全部为 0
    block_data_lens = [g1d] * g1b + [g2d] * g2b
    data_blocks: list[list[int]] = [[] for _ in block_data_lens]
    pos = 0
    max_data = max(block_data_lens)
    for i in range(max_data):
        for bi, dlen in enumerate(block_data_lens):
            if i < dlen:
                data_blocks[bi].append(codewords[pos])
                pos += 1
    ec_blocks: list[list[int]] = [[] for _ in block_data_lens]
    for i in range(ec_len):
        for bi in range(len(block_data_lens)):
            ec_blocks[bi].append(codewords[pos])
            pos += 1

    for dblk, eblk in zip(data_blocks, ec_blocks):
        full = dblk + eblk
        for root_idx in range(ec_len):
            assert _gf_poly_eval(full, _GF_EXP[root_idx]) == 0, f'RS syndrome failed on V{version}'

    # 解析 Byte 模式载荷
    flat = [b for blk in data_blocks for b in blk]
    dbits: list[int] = []
    for cw in flat:
        for shift in range(7, -1, -1):
            dbits.append((cw >> shift) & 1)

    def _read(offset: int, width: int) -> int:
        v = 0
        for bit in dbits[offset:offset + width]:
            v = (v << 1) | bit
        return v

    assert _read(0, 4) == 0b0100  # Byte mode
    cnt_w = 8 if version <= 9 else 16
    length = _read(4, cnt_w)
    out = bytes(_read(4 + cnt_w + i * 8, 8) for i in range(length))
    return out


def test_qr_iso18004_known_vectors_interleaving_and_roundtrip() -> None:
    # ISO/IEC 18004 Table C.1 / D.1 标准 BCH 向量
    assert _format_info_bits(0, 0b01) == 0x77C4
    assert _version_info_bits(7) == 0x07C94
    assert _version_info_bits(8) == 0x085BC
    assert _version_info_bits(9) == 0x09A99
    assert _version_info_bits(10) == 0x0A4D3

    # 覆盖 V1–V10（含 V10 混合块 G1=2x68 + G2=2x69 标准交织）与真实 100+ 字节 .gov.cn 长 URL
    samples = [
        ('https://gov.cn', 1),
        ('https://www.beijing.gov.cn/zhengce/zcjd/202612/t20261215_398765432100.html?source=official&channel=web&section=policy', 6),
        ('https://kw.beijing.gov.cn/art/2026/12/15/art_123456_789012345.html?dept=hitech&year=2027&batch=first&region=110000&ref=official_notice_copy_long_path_v7', 7),
        ('https://www.miit.gov.cn/jgsj/qyj/wjfb/art/2026/art_1234567890abcdef.html?token=abcdefghijklmnopqrstuvwxyz0123456789&ver=20261215&lang=zh-CN&param1=value1&param2=value2&param3=value3', 8),
        ('https://www.chinatax.gov.cn/chinatax/n363/c5210000/content.html?' + ('a=1&' * 40), 9),
        ('https://www.beijing.gov.cn/long/' + ('x' * 225), 10),
    ]
    for url, expected_ver in samples:
        ver, mat = encode_qr_matrix(url)
        assert ver == expected_ver, (url, ver, expected_ver)
        decoded = _independent_qr_decode_byte_l(ver, mat)
        assert decoded == url.encode('utf-8'), f'roundtrip mismatch on V{ver}'

        uri = generate_qr_svg_data_uri(url)
        assert uri is not None and uri.startswith('data:image/svg+xml;base64,')
        svg = base64.b64decode(uri.split(',', 1)[1]).decode('utf-8')
        assert '<svg' in svg and '</svg>' in svg

    # 超容量（> 271 字节）与非法协议安全降级 None（不抛 500）
    assert generate_qr_svg_data_uri('https://www.beijing.gov.cn/' + ('z' * 300)) is None
    assert generate_qr_svg_data_uri('javascript:alert(1)') is None
    assert generate_qr_svg_data_uri(None) is None


def test_handout_absent_published_gaps_non_active_and_isolation(
    client, session_factory, admin_token, auth_headers,
) -> None:
    with session_factory() as s:
        s.merge(m.Region(region_code='000000', region_name='全国', level='national'))
        s.merge(m.Region(region_code='110000', region_name='北京市', parent_code='000000', level='provincial'))
        s.merge(m.Industry(industry_code='I', industry_name='信息传输', is_selectable=False))
        s.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', parent_code='I', is_selectable=True))
        s.flush()
        s.merge(m.Policy(
            policy_id='POL-H-PUB', title='北京市高新技术企业支持政策', issuer='市科委',
            document_no='京科发〔2026〕8号', policy_type='资质认定',
            region_code='110000', region_name='北京市', status='closed',
            source_url='https://kw.beijing.gov.cn/art/2026/12/15/art_12345_67890.html?from=official&detail=hitech_support_policy_notice_2026_long_url',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text='第一条 支持高新技术企业认定。', raw_text_available=True,
        ))
        s.merge(m.Policy(
            policy_id='POL-H-PEND', title='待复核政策', issuer='市经信局',
            policy_type='财政补贴', region_code='110000', region_name='北京市', status='active',
            source_url='https://www.beijing.gov.cn/pend',
            content_status='full_text', auto_interpretation_enabled=True,
            raw_text='第一条 待复核正文。', raw_text_available=True,
        ))
        s.merge(m.Policy(
            policy_id='POL-H-LINK', title='仅外链政策', issuer='某部门',
            policy_type='资质认定', region_code='110000', region_name='北京市', status='active',
            source_url='https://www.beijing.gov.cn/link',
            content_status='link_only', body_status_label='正文待补充（仅外链）',
            auto_interpretation_enabled=False, raw_text=None, raw_text_available=False,
        ))
        s.commit()

    ah = auth_headers(admin_token)
    ent = client.post('/api/enterprises', json={'name': '北京双湃智安'}, headers=ah).json()
    client.post(f"/api/enterprises/{ent['id']}/activate", headers=ah)
    client.post(
        f"/api/enterprises/{ent['id']}/profile/confirm",
        json={'region_code': '110000', 'industry_code': 'I65', 'scale': '中小企业', 'qualifications': ['高新技术企业']},
        headers=ah,
    )

    with session_factory() as s:
        tid = s.query(m.Tenant).filter_by(code='policyguard').first().id
        prof_id = s.query(m.EnterpriseProfile).filter_by(enterprise_id=ent['id']).first().id
        # 仅给 POL-H-PUB 写一条已发布解读 + 一条含否/不确定的自评
        s.add(m.PolicyInterpretation(
            tenant_id=tid, enterprise_id=ent['id'], policy_id='POL-H-PUB',
            policy_version='ver1234567890abc', status='published', is_current=True,
            sections=[
                {'section': '一句话结论', 'content': '本政策面向北京市软件企业提供认定支持。'},
                {'section': '谁可能受影响', 'content': '北京市高新技术企业。'},
                {'section': '关键条件与时间', 'content': '按年度通知申报。'},
                {'section': '下一步建议', 'content': '核对自评待补项。'},
                {'section': '原文出处', 'content': '见下方核验摘录。'},
            ],
            citations=[{
                'section': '一句话结论', 'clause_id': 'CL-SECRET-1', 'clause_seq': 1,
                'clause_no': '第一条', 'file_id': 'F-SECRET', 'quote': '第一条 支持高新技术企业认定。',
                'policy_status': 'closed', 'source_url': 'https://kw.beijing.gov.cn/art/2026/12/15/art_12345_67890.html',
            }],
            model_env='prod', model_name='SecretModel',
        ))
        s.add(m.PolicyInterpretation(
            tenant_id=tid, enterprise_id=ent['id'], policy_id='POL-H-PEND',
            policy_version='verpend', status='pending_review', is_current=True,
            sections=[], citations=[],
        ))
        s.add(m.PolicySelfCheck(
            tenant_id=tid, enterprise_id=ent['id'], policy_id='POL-H-PUB',
            version_no=2, answers={'G1': 'no', 'G2': 'uncertain'},
            missing=[{'gold_id': 'G1', 'article_locator': '第二条', 'quote': '研发费用占比需达标。'}],
            uncertain_items=[{'gold_id': 'G2', 'article_locator': '第三条', 'quote': '知识产权数量需核实。'}],
        ))
        s.commit()

    # 1) available 仅含 POL-H-PUB
    avail = client.get('/api/handout/available', headers=ah)
    assert avail.status_code == 200
    assert [i['policy_id'] for i in avail.json()['items']] == ['POL-H-PUB']

    # 2) link_only -> absent (无编造段落)
    lo = client.get('/api/policies/POL-H-LINK/handout', headers=ah).json()
    assert lo['status'] == 'absent' and lo['absent_reason'] == 'link_only'
    assert lo['sections'] == [] and lo['citations'] == []

    # 3) pending_review -> absent (严禁拼凑)
    pend = client.get('/api/policies/POL-H-PEND/handout', headers=ah).json()
    assert pend['status'] == 'absent' and pend['absent_reason'] == 'pending_review'
    assert pend['sections'] == []

    # 4) published -> 完整速递 + [状态:closed] + QR SVG + 自评缺项 + 零内部敏感键泄露
    pub = client.get('/api/policies/POL-H-PUB/handout', headers=ah).json()
    assert pub['status'] == 'published'
    assert pub['policy']['status_marker'] == '[状态:closed]'
    assert pub['qr_data_uri'] and pub['qr_data_uri'].startswith('data:image/svg+xml;base64,')
    assert len(pub['sections']) == 5
    assert pub['self_check']['version_no'] == 2
    assert len(pub['self_check']['no_items']) == 1
    assert len(pub['self_check']['uncertain_items']) == 1
    assert 'model_env' not in pub and 'model_name' not in pub
    assert 'clause_id' not in pub['citations'][0] and 'file_id' not in pub['citations'][0]
    for banned in ('score', 'pass_rate', 'eligible', 'qualification_verdict'):
        assert banned not in pub['self_check']

    # 5) tenant_id 注入 -> 422；跨租户 profile_id -> 404
    assert client.get('/api/policies/POL-H-PUB/handout?tenant_id=2', headers=ah).status_code == 422
    assert client.get('/api/handout/available?tenant_id=2', headers=ah).status_code == 422

    t_b = client.post('/api/auth/tenants', json={'name': '租户B', 'code': 'tenant_h_b'}, headers=ah).json()['id']
    client.post(
        '/api/auth/users',
        json={'username': 'h_b_u', 'display_name': 'B', 'password': 'UserPass123!', 'role': 'reader', 'tenant_id': t_b},
        headers=ah,
    )
    bh = auth_headers(client.post('/api/auth/login', json={'username': 'h_b_u', 'password': 'UserPass123!'}).json()['token'])
    assert client.get(f'/api/policies/POL-H-PUB/handout?profile_id={prof_id}', headers=bh).status_code == 404
    assert client.get(f'/api/handout/available?profile_id={prof_id}', headers=bh).status_code == 404


def test_ui_config_double_lock(session_factory, monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app(session_factory=session_factory, auto_init_db=False)
    tc = TestClient(app)

    # 1) 默认关闭
    monkeypatch.delenv('ENABLE_DEMO_QUICK_LOGIN', raising=False)
    monkeypatch.setenv('DEBUG', '1')
    assert tc.get('/api/config/ui').json() == {
        'show_demo_login': False, 'show_roadmap': False, 'demo_accounts': [],
    }

    # 2) 双开 -> 返回三角色快捷填充
    monkeypatch.setenv('ENABLE_DEMO_QUICK_LOGIN', '1')
    monkeypatch.setenv('DEBUG', '1')
    res_on = tc.get('/api/config/ui').json()
    assert res_on['show_demo_login'] is True
    assert len(res_on['demo_accounts']) == 3

    # 3) ENABLE=1 但 DEBUG=0（生产）-> 物理锁死关闭
    monkeypatch.setenv('ENABLE_DEMO_QUICK_LOGIN', '1')
    monkeypatch.setenv('DEBUG', '0')
    assert tc.get('/api/config/ui').json() == {
        'show_demo_login': False, 'show_roadmap': False, 'demo_accounts': [],
    }


def test_c8_modules_have_no_print_or_demo_tenant() -> None:
    for p in (Path('core/handout.py'), Path('backend/routers/handouts.py')):
        text = p.read_text(encoding='utf-8')
        assert 'print(' not in text, f'{p} contains print('
        assert 'DEMO_TENANT' not in text, f'{p} contains DEMO_TENANT'
