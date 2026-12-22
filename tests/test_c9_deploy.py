# -*- coding: utf-8 -*-
"""C9 · 通用内网生产打包、预检门禁、一键幂等初始化与活文档卫生测试（全离线）。"""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess

from sqlalchemy import create_engine, inspect

from backend.main import parse_cors_origins
from scripts.check_prod_env import validate_prod_env
from scripts.init_prod import run_init_prod
from scripts.package_offline_bundle import build_offline_bundle

ROOT = Path(__file__).resolve().parents[1]


def _valid_prod_env(**overrides) -> dict[str, str]:
    base = {
        'DEBUG': '0',
        'ENABLE_DEMO_QUICK_LOGIN': '0',
        'ENABLE_API_DOCS': '0',
        'LOGIN_CAPTCHA_REQUIRED': '1',
        'LOGIN_AGREEMENT_REQUIRED': '1',
        'STRICT_INNER_MODEL_ONLY': 'true',
        'MODEL_ENV': 'prod',
        'AUTH_SECRET': 'A' * 48,
        'POSTGRES_PASSWORD': 'StrongPgPassword9!',
        'POLICYGUARD_ADMIN_PASSWORD': 'StrongAdminPass9!',
        'POLICYGUARD_REVIEWER_PASSWORD': 'StrongReviewPass9!',
        'POLICYGUARD_READER_PASSWORD': 'StrongReaderPass9!',
        'CORS_ORIGINS': 'http://10.0.2.150:8084',
        'PRIVATE_API_KEY': '',
        'SEED_DEMO_DATA': '0',
    }
    base.update(overrides)
    return base


def test_check_prod_env_blocks_insecure_and_never_leaks_secrets():
    errs, warns = validate_prod_env(_valid_prod_env())
    assert errs == []
    assert any('PRIVATE_API_KEY' in w for w in warns)

    bad_cases = [
        ('DEBUG', '1'),
        ('ENABLE_DEMO_QUICK_LOGIN', '1'),
        ('ENABLE_API_DOCS', '1'),
        ('LOGIN_CAPTCHA_REQUIRED', '0'),
        ('LOGIN_AGREEMENT_REQUIRED', '0'),
        ('STRICT_INNER_MODEL_ONLY', 'false'),
        ('MODEL_ENV', 'demo'),
        ('AUTH_SECRET', 'policyguard-dev-secret-change-me'),
        ('AUTH_SECRET', 'short-secret'),
        ('POSTGRES_PASSWORD', 'policyguard-dev-password'),
        ('POLICYGUARD_ADMIN_PASSWORD', 'CHANGE_ME_ADMIN'),
        ('POLICYGUARD_READER_PASSWORD', '123456'),
        ('CORS_ORIGINS', '*'),
        ('CORS_ORIGINS', 'http://<内网虚拟机IP>:8084'),
        ('CORS_ORIGINS', ''),
    ]
    for k, v in bad_cases:
        errs, _ = validate_prod_env(_valid_prod_env(**{k: v}))
        assert errs, f'expected blocking error for {k}={v}'
        # 严禁回显秘密值明文
        if k in ('AUTH_SECRET', 'POSTGRES_PASSWORD', 'POLICYGUARD_ADMIN_PASSWORD', 'POLICYGUARD_READER_PASSWORD'):
            assert all(v not in msg for msg in errs)


def test_parse_cors_origins_dynamic_and_rejects_wildcard():
    merged = parse_cors_origins('http://10.0.2.150:8084, http://10.0.2.151/, *, https://*.evil.com, ftp://bad')
    assert 'http://10.0.2.150:8084' in merged
    assert 'http://10.0.2.151' in merged
    assert '*' not in merged
    assert not any('*' in o for o in merged)
    assert not any(o.startswith('ftp://') for o in merged)


def test_init_prod_idempotent_on_sqlite(tmp_path, monkeypatch):
    monkeypatch.setenv('SEED_DEMO_DATA', '0')
    monkeypatch.setenv('POLICYGUARD_ADMIN_PASSWORD', 'AdminInitPass9!')
    monkeypatch.setenv('POLICYGUARD_REVIEWER_PASSWORD', 'ReviewInitPass9!')
    monkeypatch.setenv('POLICYGUARD_READER_PASSWORD', 'ReaderInitPass9!')
    db_path = tmp_path / 'prod_init.db'
    db_url = f'sqlite:///{db_path.as_posix()}'
    eng = create_engine(db_url)

    first = run_init_prod(engine=eng, database_url=db_url, skip_import=True)
    assert first['ok'] is True
    assert first['demo_seed']['skipped'] is True
    assert 'AdminInitPass9!' not in str(first)
    tables = set(inspect(eng).get_table_names())
    assert {'platform_settings', 'http_traffic_logs', 'user_notifications', 'tenant_dictionaries', 'policies'}.issubset(tables)

    second = run_init_prod(engine=eng, database_url=db_url, skip_import=True)
    assert second['ok'] is True
    assert second['counts'] == first['counts']
    assert second['migrations']['c8_5a_security_logs_branding']['platform_settings_row_seeded'] is False
    assert second['migrations']['c8_5b_notify_dict_search']['users_department_code_added'] is False
    eng.dispose()


def test_package_offline_bundle_dry_run_whitelist_and_exclusions():
    if not (ROOT / 'docker-compose.prod.yml').is_file() or not (ROOT / 'deploy/install.sh').is_file():
        return
    report = build_offline_bundle(root=ROOT, skip_images=True, dry_run=True)
    assert report['ok'] is True
    assert report['dry_run'] is True
    files = report['included_files']
    assert 'docker-compose.prod.yml' in files
    assert 'docker-compose.yml' in files
    assert 'install.sh' in files and 'ctl.sh' in files and 'uninstall.sh' in files
    assert any(f.startswith('config/') for f in files)
    assert any(f.startswith('deploy/') for f in files)
    assert any(f.startswith('frontend/dist/') for f in files)
    assert any(f.startswith('data/migration/') for f in files)
    for bad in ('.env', '.git', 'pgdata', 'tests', 'node_modules'):
        assert not any(bad in f.split('/') for f in files), bad
    assert 'deploy/.env.prod.example' in files
    assert 'deploy/searxng/settings.yml' in files

    report_with_imgs = build_offline_bundle(root=ROOT, skip_images=False, dry_run=True)
    imgs = report_with_imgs['images']
    assert len(imgs) == 5, imgs
    assert any(
        item['image'] == 'docker.io/searxng/searxng:latest'
        and item['file'] == 'images/searxng-latest.tar.gz'
        for item in imgs
    ), imgs


def test_shell_scripts_lf_and_bash_syntax():
    bash_bin = shutil.which('bash')
    for rel in ('deploy/install.sh', 'deploy/ctl.sh', 'deploy/uninstall.sh'):
        p = ROOT / rel
        if not p.is_file():
            continue
        raw = p.read_bytes()
        assert not raw.startswith(b'\xef\xbb\xbf'), rel
        assert b'\r\n' not in raw, f'{rel} must use LF line endings'
        if bash_bin:
            proc = subprocess.run([bash_bin, '-n', str(p)], capture_output=True, text=True)
            assert proc.returncode == 0, f'{rel}: {proc.stderr}'


def test_live_docs_have_no_209_or_vpn_and_scripts_hygiene():
    for rel in ('scripts/check_prod_env.py', 'scripts/init_prod.py', 'scripts/package_offline_bundle.py'):
        txt = (ROOT / rel).read_text(encoding='utf-8')
        assert 'print(' not in txt, rel
        assert 'DEMO_TENANT' not in txt, rel

    live_docs = (
        '.env.example',
        'HANDOVER.md',
        'INTERFACE.md',
        'docs/architecture/00-架构方案.md',
        'docs/architecture/03-任务卡总览.md',
        'docs/ops/README.md',
        'docs/ops/内网生产部署手册.md',
        'docs/delivery/README.md',
        'deploy/.env.prod.example',
    )
    for rel in live_docs:
        p = ROOT / rel
        if not p.is_file():
            continue
        txt = p.read_text(encoding='utf-8')
        assert not re.search(r'\b\d{1,3}(?:\.\d{1,3}){2}\.209\b', txt), f'{rel} still contains .209 IP'
        assert 'vpn' not in txt.lower(), f'{rel} still contains VPN'


def test_discovery_env_templates_and_compose_passthrough():
    required_vars = (
        'DISCOVERY_SEARCH_PROVIDER',
        'DISCOVERY_SEARCH_ENDPOINT',
        'DISCOVERY_SEARCH_API_KEY',
        'DISCOVERY_SCHEDULE_ENABLED',
        'DISCOVERY_SCHEDULE_INTERVAL_HOURS',
    )
    for rel in ('.env.example', 'deploy/.env.prod.example', 'docker-compose.yml', 'docker-compose.prod.yml'):
        p = ROOT / rel
        if not p.is_file():
            continue
        txt = p.read_text(encoding='utf-8')
        for var in required_vars:
            assert var in txt, f'{rel} 缺少环境变量透传或定义：{var}'
        if rel in ('.env.example', 'deploy/.env.prod.example'):
            assert 'DISCOVERY_SEARCH_PROVIDER=auto' in txt, f'{rel} 默认须设 DISCOVERY_SEARCH_PROVIDER=auto'
            assert 'DISCOVERY_SEARCH_ENDPOINT=http://searxng:8080/search' in txt, f'{rel} 默认须直连 http://searxng:8080/search'
            assert 'DISCOVERY_SCHEDULE_ENABLED=0' in txt, f'{rel} 默认须设 DISCOVERY_SCHEDULE_ENABLED=0'
            assert 'DISCOVERY_SCHEDULE_INTERVAL_HOURS=24' in txt, f'{rel} 默认须设 DISCOVERY_SCHEDULE_INTERVAL_HOURS=24'
            assert txt.count('DISCOVERY_SEARCH_PROVIDER=') == 1, f'{rel} 存在重复 DISCOVERY_SEARCH_PROVIDER'
            assert txt.count('DISCOVERY_SEARCH_ENDPOINT=') == 1, f'{rel} 存在重复 DISCOVERY_SEARCH_ENDPOINT'
        if rel in ('docker-compose.yml', 'docker-compose.prod.yml'):
            assert 'DISCOVERY_SEARCH_PROVIDER:-auto' in txt, f'{rel} 默认须设 auto'
            assert 'DISCOVERY_SEARCH_ENDPOINT:-http://searxng:8080/search' in txt, f'{rel} 默认须设 http://searxng:8080/search'
            assert 'DISCOVERY_SCHEDULE_ENABLED:-0' in txt, f'{rel} 默认须锁 0'
            assert 'DISCOVERY_SCHEDULE_INTERVAL_HOURS:-24' in txt, f'{rel} 默认须设 24'

    dc = ROOT / 'docker-compose.yml'
    if dc.is_file():
        dc_txt = dc.read_text(encoding='utf-8')
        assert '\n  searxng:' in dc_txt
        searxng_block = dc_txt.split('\n  searxng:', 1)[1]
        assert 'docker.io/searxng/searxng:latest' in searxng_block
        assert 'profiles: ["search"]' not in dc_txt
        assert 'healthcheck:' in searxng_block
        assert 'ports:' not in searxng_block
        assert 'expose:' in searxng_block
        app_block = dc_txt.split('\n  postgres:', 1)[0]
        if 'depends_on:' in app_block:
            assert 'searxng' not in app_block.split('depends_on:', 1)[1]
    dcp = ROOT / 'docker-compose.prod.yml'
    if dcp.is_file():
        assert '\n  searxng:' not in dcp.read_text(encoding='utf-8')
    sx = ROOT / 'deploy/searxng/settings.yml'
    if sx.is_file():
        sx_txt = sx.read_text(encoding='utf-8')
        assert 'ultrasecretkey' not in sx_txt
        assert 'json' in sx_txt
