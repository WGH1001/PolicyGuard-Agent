# -*- coding: utf-8 -*-
"""C8.5a · 账户安全增强、纯 ASGI 流量日志与品牌主题样式专项测试（全离线 0-Token）。"""
from __future__ import annotations

import base64
from datetime import datetime
import io
from pathlib import Path
import struct
import zlib

from PIL import Image
import pytest
from starlette.middleware.base import BaseHTTPMiddleware

from backend.middleware.traffic_log import TrafficLogMiddleware
from backend.models import AuditLog, HttpTrafficLog, Tenant
from core import platform_security as ps
from scripts.migrate_c8_5a_security_logs_branding import migrate

ROOT = Path(__file__).resolve().parents[1]


def _make_png_bytes(width: int = 32, height: int = 32, color=(37, 99, 235, 255)) -> bytes:
    buf = io.BytesIO()
    img = Image.new('RGBA', (width, height), color)
    img.save(buf, format='PNG')
    return buf.getvalue()


def _make_tiny_header_png(width: int, height: int) -> bytes:
    """构造仅含合法 PNG IHDR 的极小字节流（用于验证像素上限拦截而不占大内存）。"""
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack('>I', len(data)) + ctype + data + struct.pack('>I', crc)

    ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    raw = b'\x00' * (width * 3 + 1)
    idat = zlib.compress(raw)
    return b'\x89PNG\r\n\x1a\n' + _chunk(b'IHDR', ihdr) + _chunk(b'IDAT', idat) + _chunk(b'IEND', b'')


def test_captcha_svg_one_time_case_insensitive_and_rate_limit(client, monkeypatch):
    monkeypatch.setenv('LOGIN_CAPTCHA_REQUIRED', '1')
    res = client.get('/api/auth/captcha')
    assert res.status_code == 200
    body = res.json()
    assert body['image_data_url'].startswith('data:image/svg+xml;base64,')
    assert body['expires_in_sec'] == 180
    svg_text = base64.b64decode(body['image_data_url'].split(',', 1)[1]).decode('utf-8')
    assert '<svg' in svg_text and '<script' not in svg_text.lower()

    cid = body['captcha_id']
    # 读取进程内预期码验证忽略大小写与一次性消费（防重放）
    expected = ps._captcha_store[cid][0]
    assert not any(bad in expected for bad in ('0', 'o', '1', 'i', 'l'))

    # 缺少验证码 -> 422 captcha_invalid
    r_miss = client.post('/api/auth/login', json={'username': 'admin', 'password': 'AdminPass123!'})
    assert r_miss.status_code == 422
    assert r_miss.json()['detail']['code'] == 'captcha_invalid'

    # 正确大写验证码放行
    r_ok = client.post('/api/auth/login', json={
        'username': 'admin',
        'password': 'AdminPass123!',
        'captcha_id': cid,
        'captcha_code': expected.upper(),
    })
    assert r_ok.status_code == 200

    # 重放同一验证码 -> 422 captcha_invalid
    r_replay = client.post('/api/auth/login', json={
        'username': 'admin',
        'password': 'AdminPass123!',
        'captcha_id': cid,
        'captcha_code': expected,
    })
    assert r_replay.status_code == 422
    assert r_replay.json()['detail']['code'] == 'captcha_invalid'

    # IP 限流 30 次/分钟
    ps.reset_captcha_state()
    headers = {'X-Forwarded-For': '203.0.113.9, 10.0.0.1'}
    for _ in range(ps.CAPTCHA_RATE_LIMIT_MAX):
        assert client.get('/api/auth/captcha', headers=headers).status_code == 200
    assert client.get('/api/auth/captcha', headers=headers).status_code == 429


def test_agreement_enforcement_and_content(client, monkeypatch):
    agr = client.get('/api/auth/agreement')
    assert agr.status_code == 200
    data = agr.json()
    joined = ''.join(s['heading'] + s['body'] for s in data['sections'])
    assert '租户' in joined and '隔离' in joined
    assert '内网模型' in joined and '不出' in joined
    assert '不构成官方申报资格认定' in joined

    monkeypatch.setenv('LOGIN_AGREEMENT_REQUIRED', '1')
    r_block = client.post('/api/auth/login', json={'username': 'admin', 'password': 'AdminPass123!'})
    assert r_block.status_code == 422
    assert r_block.json()['detail']['code'] == 'agreement_required'

    r_ok = client.post('/api/auth/login', json={
        'username': 'admin',
        'password': 'AdminPass123!',
        'agreement_accepted': True,
    })
    assert r_ok.status_code == 200


def test_password_policy_unified_three_endpoints_and_409_vs_422(client, admin_token, reader_token, auth_headers):
    adm_hdr = auth_headers(admin_token)
    rdr_hdr = auth_headers(reader_token)

    # 默认最小长度 8：7 位弱密码被拦截（422 password_policy_violation）
    r_short = client.post('/api/auth/users', headers=adm_hdr, json={
        'username': 'newuser_short',
        'display_name': '短密码',
        'password': 'abcdefg',
        'role': 'reader',
        'tenant_id': 1,
    })
    assert r_short.status_code == 422
    assert r_short.json()['detail']['code'] == 'password_policy_violation'

    # 用户名重复必须返回 409（不与 422 密码策略混淆）
    r_dup = client.post('/api/auth/users', headers=adm_hdr, json={
        'username': 'reader',
        'display_name': '重名',
        'password': 'short',
        'role': 'reader',
        'tenant_id': 1,
    })
    assert r_dup.status_code == 409

    # 开启强组合策略（10 位 + 大小写 + 数字 + 特殊字符）
    r_pol = client.put('/api/platform/security-policy', headers=adm_hdr, json={
        'password_min_length': 10,
        'password_require_upper': True,
        'password_require_lower': True,
        'password_require_digit': True,
        'password_require_special': True,
        'login_captcha_required': None,
        'login_agreement_required': None,
    })
    assert r_pol.status_code == 200
    assert r_pol.json()['password_min_length'] == 10

    # 1) 建号被拦截 -> 放行
    assert client.post('/api/auth/users', headers=adm_hdr, json={
        'username': 'strong_user',
        'display_name': '强密码用户',
        'password': 'weakpassword',
        'role': 'reader',
        'tenant_id': 1,
    }).status_code == 422

    r_created = client.post('/api/auth/users', headers=adm_hdr, json={
        'username': 'strong_user',
        'display_name': '强密码用户',
        'password': 'StrongPass1!',
        'role': 'reader',
        'tenant_id': 1,
    })
    assert r_created.status_code == 200
    uid = r_created.json()['id']

    # 2) 管理员重置密码
    r_reset_bad = client.post(f'/api/auth/users/{uid}/reset-password', headers=adm_hdr, json={
        'new_password': 'onlylowercaseletters',
    })
    assert r_reset_bad.status_code == 422
    assert r_reset_bad.json()['detail']['code'] == 'password_policy_violation'
    assert client.post(f'/api/auth/users/{uid}/reset-password', headers=adm_hdr, json={
        'new_password': 'ResetPass2@',
    }).status_code == 200

    # 3) 用户自助改密
    r_chg_bad = client.post('/api/auth/password', headers=rdr_hdr, json={
        'old_password': 'ReaderPass123!',
        'new_password': 'short',
    })
    assert r_chg_bad.status_code == 422
    assert r_chg_bad.json()['detail']['code'] == 'password_policy_violation'

    r_chg_wrong_old = client.post('/api/auth/password', headers=rdr_hdr, json={
        'old_password': 'WrongOldPassword1!',
        'new_password': 'NewStrongPass3#',
    })
    assert r_chg_wrong_old.status_code == 401

    assert client.post('/api/auth/password', headers=rdr_hdr, json={
        'old_password': 'ReaderPass123!',
        'new_password': 'NewStrongPass3#',
    }).status_code == 200


def test_pure_asgi_traffic_logs_redaction_skip_and_fifo(client, session_factory, admin_token, reviewer_token, reader_token, auth_headers, monkeypatch):
    assert not issubclass(TrafficLogMiddleware, BaseHTTPMiddleware)

    # IPv4/IPv6 脱敏与 query 敏感键脱敏
    assert ps.mask_ip('192.168.10.25') == '192.168.10.*'
    assert ps.mask_ip('2001:db8::1') == '2001:0db8:0000:0000::*'
    redacted = ps.redact_query_string('keyword=高新&token=SECRET123&api_key=XYZ&page=1&captcha_code=ABCD&sig=SIGVAL')
    assert 'SECRET123' not in redacted and 'XYZ' not in redacted and 'ABCD' not in redacted and 'SIGVAL' not in redacted
    assert 'token=%2A%2A%2A' in redacted or 'token=***' in redacted
    assert 'page=1' in redacted

    # 健康检查与 OPTIONS 不落流量表
    assert client.get('/api/health').status_code == 200
    assert client.get('/api/health/ready').status_code == 200
    client.options('/api/policies')

    # 发送带敏感 query 与 X-Forwarded-For 的请求
    adm_hdr = {**auth_headers(admin_token), 'X-Forwarded-For': '10.20.30.40, 172.16.0.1'}
    r = client.get('/api/platform/branding?token=TOPSECRET&foo=bar', headers=adm_hdr)
    assert r.status_code == 200

    # 非管理员 403
    assert client.get('/api/audit/traffic-logs', headers=auth_headers(reader_token)).status_code == 403
    assert client.get('/api/audit/traffic-logs', headers=auth_headers(reviewer_token)).status_code == 403
    assert client.get('/api/audit/traffic-export.csv', headers=auth_headers(reader_token)).status_code == 403

    tl = client.get('/api/audit/traffic-logs?path_prefix=/api/platform/branding', headers=auth_headers(admin_token))
    assert tl.status_code == 200
    payload = tl.json()
    assert payload['total'] >= 1
    assert payload['summary']['total_requests'] == payload['total']
    hit = payload['items'][0]
    assert hit['client_ip_masked'] == '10.20.30.*'
    assert 'TOPSECRET' not in (hit['query_redacted'] or '')
    assert 'foo=bar' in (hit['query_redacted'] or '')
    assert hit['user_name'] == 'admin'

    # 确认健康检查未写入
    with session_factory() as s:
        health_rows = s.query(HttpTrafficLog).filter(HttpTrafficLog.path.like('/api/health%')).count()
        assert health_rows == 0

    # CSV 导出含 UTF-8-SIG BOM
    csv_resp = client.get('/api/audit/traffic-export.csv', headers=auth_headers(admin_token))
    assert csv_resp.status_code == 200
    assert csv_resp.content.startswith(b'\xef\xbb\xbf')
    assert '脱敏参数' in csv_resp.content.decode('utf-8-sig')

    # FIFO 裁剪上限测试
    monkeypatch.setenv('TRAFFIC_LOG_MAX_ROWS', '4')
    for idx in range(6):
        client.get(f'/api/platform/branding?n={idx}', headers=auth_headers(admin_token))
    with session_factory() as s:
        assert s.query(HttpTrafficLog).count() <= 4


def test_audit_categories_legacy_null_fallback_and_csv_formula_guard(client, session_factory, admin_token, auth_headers):
    with session_factory() as s:
        # 注入历史 NULL 分类与公式注入危险字符
        s.add_all([
            AuditLog(user_name='admin', role='admin', tenant_id=1, category=None, action='admin_create_user', target='user:x', detail='=cmd|calc'),
            AuditLog(user_name='reviewer', role='reviewer', tenant_id=1, category=None, action='review_decision', target='/api/reviews/1/decide', detail='approve'),
            AuditLog(user_name='admin', role='admin', tenant_id=1, category=None, action='manual_import_policy', target='/api/policies/import', detail='doc'),
            AuditLog(user_name='reader', role='reader', tenant_id=1, category=None, action='login', target='user:reader', detail='ok'),
        ])
        s.commit()

    hdr = auth_headers(admin_token)
    for cat, expected_action in (
        ('permission_change', 'admin_create_user'),
        ('approval_action', 'review_decision'),
        ('other_feature', 'manual_import_policy'),
        ('user_operation', 'login'),
    ):
        res = client.get(f'/api/audit/logs?category={cat}', headers=hdr)
        assert res.status_code == 200
        actions = [it['action'] for it in res.json()['items']]
        assert expected_action in actions
        assert all(it['category'] == cat for it in res.json()['items'])

    # CSV BOM + 日志分类列 + 公式注入前置 \t
    csv_res = client.get('/api/audit/export.csv?category=permission_change', headers=hdr)
    assert csv_res.status_code == 200
    assert csv_res.content.startswith(b'\xef\xbb\xbf')
    text = csv_res.content.decode('utf-8-sig')
    assert '日志分类' in text
    assert '\t=cmd|calc' in text


def test_branding_logo_validation_and_ui_config_unchanged(client, admin_token, reader_token, auth_headers):
    adm_hdr = auth_headers(admin_token)
    rdr_hdr = auth_headers(reader_token)

    # /api/config/ui 契约严禁改动
    ui_cfg = client.get('/api/config/ui').json()
    assert set(ui_cfg.keys()) == {'show_demo_login', 'show_roadmap', 'demo_accounts'}

    # 公开读取branding
    pub = client.get('/api/platform/branding')
    assert pub.status_code == 200
    assert pub.json()['brand_title'] == '策衡'
    assert pub.json()['brand_theme'] == 'light'

    # 非管理员拒绝写入
    assert client.put('/api/platform/branding', headers=rdr_hdr, json={'brand_title': '越权'}).status_code == 403
    assert client.post(
        '/api/platform/branding/logo',
        headers=rdr_hdr,
        files={'file': ('logo.png', _make_png_bytes(), 'image/png')},
    ).status_code == 403
    assert client.get('/api/platform/security-policy', headers=rdr_hdr).status_code == 403

    # 更新标题与主题
    upd = client.put('/api/platform/branding', headers=adm_hdr, json={
        'brand_title': '双湃智策',
        'brand_subtitle': '内网政策预审中心',
        'brand_logo_preset': 'compass',
        'brand_theme': 'navy',
    })
    assert upd.status_code == 200
    assert upd.json()['brand_title'] == '双湃智策'
    assert upd.json()['brand_theme'] == 'navy'

    # 禁止 SVG
    svg_res = client.post(
        '/api/platform/branding/logo',
        headers=adm_hdr,
        files={'file': ('evil.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', 'image/svg+xml')},
    )
    assert svg_res.status_code == 422
    assert svg_res.json()['detail']['code'] == 'unsupported_logo_format'

    # 禁止伪造 PNG 头
    fake_res = client.post(
        '/api/platform/branding/logo',
        headers=adm_hdr,
        files={'file': ('fake.png', b'not a png', 'image/png')},
    )
    assert fake_res.status_code == 422

    # 超 512KB -> 413
    big_res = client.post(
        '/api/platform/branding/logo',
        headers=adm_hdr,
        files={'file': ('big.png', b'\x89PNG\r\n\x1a\n' + b'0' * (512 * 1024 + 64), 'image/png')},
    )
    assert big_res.status_code == 413
    assert big_res.json()['detail']['code'] == 'logo_too_large'

    # 超大分辨率（>4096×4096）拦截
    bomb_png = _make_tiny_header_png(5000, 10)
    bomb_res = client.post(
        '/api/platform/branding/logo',
        headers=adm_hdr,
        files={'file': ('bomb.png', bomb_png, 'image/png')},
    )
    assert bomb_res.status_code == 422
    assert bomb_res.json()['detail']['code'] == 'logo_dimensions_exceeded'

    # 合法 PNG 上传并清除
    ok_logo = client.post(
        '/api/platform/branding/logo',
        headers=adm_hdr,
        files={'file': ('logo.png', _make_png_bytes(400, 200), 'image/png')},
    )
    assert ok_logo.status_code == 200
    assert ok_logo.json()['brand_logo_preset'] == 'custom'
    assert ok_logo.json()['brand_logo_data_url'].startswith('data:image/png;base64,')

    cleared = client.put('/api/platform/branding', headers=adm_hdr, json={
        'brand_title': '策衡',
        'brand_subtitle': '企业政策资质预审',
        'brand_logo_preset': 'shield',
        'brand_theme': 'light',
        'clear_logo': True,
    })
    assert cleared.status_code == 200
    assert cleared.json()['brand_logo_data_url'] is None
    assert cleared.json()['brand_logo_preset'] == 'shield'


def test_sqlite_migration_idempotent(tmp_path):
    from sqlalchemy import create_engine, text

    db_path = tmp_path / 'legacy.db'
    eng = create_engine(f'sqlite:///{db_path.as_posix()}')
    with eng.begin() as conn:
        conn.execute(text('CREATE TABLE tenants (id INTEGER PRIMARY KEY, code VARCHAR(64), name VARCHAR(128))'))
        conn.execute(text("INSERT INTO tenants VALUES (1, 't1', 'T1')"))
        conn.execute(text(
            'CREATE TABLE audit_logs ('
            'id INTEGER PRIMARY KEY AUTOINCREMENT, '
            'user_name VARCHAR(64) NOT NULL, '
            'role VARCHAR(16) NOT NULL, '
            'tenant_id INTEGER, '
            'action VARCHAR(64) NOT NULL, '
            'target VARCHAR(256), '
            'detail TEXT, '
            'created_at DATETIME NOT NULL)'
        ))
        conn.execute(text(
            "INSERT INTO audit_logs (user_name, role, tenant_id, action, target, detail, created_at) "
            "VALUES ('admin', 'admin', 1, 'admin_create_user', 'user:a', 'ok', :ts)"
        ), {'ts': datetime.now().isoformat()})

    first = migrate(eng)
    assert first['platform_settings_table_created'] is True
    assert first['platform_settings_row_seeded'] is True
    assert first['http_traffic_logs_table_created'] is True
    assert first['audit_logs_category_added'] is True
    assert first['audit_logs_backfilled'] == 1

    second = migrate(eng)
    assert second['platform_settings_table_created'] is False
    assert second['platform_settings_row_seeded'] is False
    assert second['http_traffic_logs_table_created'] is False
    assert second['audit_logs_category_added'] is False
    assert second['audit_logs_category_index_added'] is False
    assert second['audit_logs_backfilled'] == 0
    eng.dispose()


def test_c8_5a_hygiene_and_print_reset():
    for rel in (
        'core/platform_security.py',
        'backend/middleware/traffic_log.py',
        'backend/routers/platform.py',
        'scripts/migrate_c8_5a_security_logs_branding.py',
    ):
        txt = (ROOT / rel).read_text(encoding='utf-8')
        assert 'print(' not in txt, rel
        assert 'DEMO_TENANT' not in txt, rel

    css_src = ROOT / 'frontend/src/styles/main.css'
    if css_src.is_file():
        css = css_src.read_text(encoding='utf-8')
        assert '[data-theme="slate"]' in css
        assert '[data-theme="navy"]' in css
        assert '@media print' in css
        print_part = css.split('@media print', 1)[1]
        assert '--bg: #ffffff !important' in print_part
        assert '--txt: #0f172a !important' in print_part
    else:
        # 容器运行镜像不含 frontend/src，校验已打包的 dist CSS 产物
        bundles = list((ROOT / 'frontend/dist/assets').glob('index-*.css'))
        assert bundles, 'missing built css bundle'
        bundled_css = '\n'.join(p.read_text(encoding='utf-8') for p in bundles)
        assert 'data-theme="slate"' in bundled_css or "data-theme=slate" in bundled_css
        assert 'data-theme="navy"' in bundled_css or "data-theme=navy" in bundled_css
        assert '@media print' in bundled_css
        assert '--bg:#fff' in bundled_css or '--bg: #ffffff' in bundled_css or '--bg:#ffffff' in bundled_css
