# -*- coding: utf-8 -*-
"""C9 · 生产环境变量安全预检门禁（严禁打印任何密码/密钥明文）。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Mapping, Optional

_KNOWN_BAD_SECRETS = frozenset({
    'policyguard-dev-secret-change-me',
    'dev-secret-contract-review-agent',
    'c0-test-auth-secret-not-for-production',
})
_KNOWN_BAD_PASSWORDS = frozenset({
    'policyguard-dev-password',
})
_TRUTHY = frozenset({'1', 'true', 'yes', 'on'})
_FALSY = frozenset({'0', 'false', 'no', 'off', ''})


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding='utf-8').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('export '):
            line = line[7:].strip()
        if '=' not in line:
            continue
        key, val = line.split('=', 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        values[key] = val
    return values


def _is_placeholder(val: str) -> bool:
    upper = (val or '').upper()
    return 'CHANGE_ME_' in upper or '<内网虚拟机IP>' in (val or '')


def validate_prod_env(env: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """校验生产环境配置字典，返回 (blocking_errors, warnings)；绝不回显明文值。"""
    errors: list[str] = []
    warnings: list[str] = []

    debug_val = str(env.get('DEBUG', '')).strip().lower()
    if debug_val != '0':
        errors.append('DEBUG 必须显式设为 0（当前不满足生产安全基线）')

    demo_login = str(env.get('ENABLE_DEMO_QUICK_LOGIN', '')).strip().lower()
    if demo_login not in _FALSY:
        errors.append('ENABLE_DEMO_QUICK_LOGIN 必须为 0（严禁在生产环境开启演示快捷填充）')

    api_docs = str(env.get('ENABLE_API_DOCS', '')).strip().lower()
    if api_docs in _TRUTHY:
        errors.append('ENABLE_API_DOCS 必须关闭（设为 0 或留空）')

    captcha_req = str(env.get('LOGIN_CAPTCHA_REQUIRED', '')).strip().lower()
    if captcha_req not in _TRUTHY:
        errors.append('LOGIN_CAPTCHA_REQUIRED 必须设为 1')

    agreement_req = str(env.get('LOGIN_AGREEMENT_REQUIRED', '')).strip().lower()
    if agreement_req not in _TRUTHY:
        errors.append('LOGIN_AGREEMENT_REQUIRED 必须设为 1')

    strict_inner = str(env.get('STRICT_INNER_MODEL_ONLY', '')).strip().lower()
    if strict_inner not in _TRUTHY:
        errors.append('STRICT_INNER_MODEL_ONLY 必须设为 true（严禁放开公网模型出口）')

    model_env = str(env.get('MODEL_ENV', 'prod')).strip().lower()
    if model_env and model_env != 'prod':
        errors.append('MODEL_ENV 必须为 prod')

    auth_secret = str(env.get('AUTH_SECRET', '')).strip()
    if not auth_secret:
        errors.append('AUTH_SECRET 缺失')
    elif auth_secret in _KNOWN_BAD_SECRETS or _is_placeholder(auth_secret):
        errors.append('AUTH_SECRET 仍为开发默认值或占位符，请替换为强随机串')
    elif len(auth_secret) < 32:
        errors.append('AUTH_SECRET 长度必须至少为 32 位')

    for pw_key in (
        'POSTGRES_PASSWORD',
        'POLICYGUARD_ADMIN_PASSWORD',
        'POLICYGUARD_REVIEWER_PASSWORD',
        'POLICYGUARD_READER_PASSWORD',
    ):
        pw_val = str(env.get(pw_key, '')).strip()
        if not pw_val:
            errors.append(f'{pw_key} 缺失')
        elif pw_val in _KNOWN_BAD_PASSWORDS or _is_placeholder(pw_val):
            errors.append(f'{pw_key} 仍为开发默认口令或占位符，请替换为强密码')
        elif len(pw_val) < 8:
            errors.append(f'{pw_key} 长度不能少于 8 位')

    cors_raw = str(env.get('CORS_ORIGINS', '')).strip()
    if not cors_raw:
        errors.append('CORS_ORIGINS 缺失（请填写实际内网访问地址，多个用逗号分隔）')
    elif '*' in cors_raw:
        errors.append('CORS_ORIGINS 严禁包含通配符 *')
    elif _is_placeholder(cors_raw) or '<' in cors_raw or '>' in cors_raw:
        errors.append('CORS_ORIGINS 仍含占位符，请填写实际内网访问地址')
    else:
        origins = [p.strip() for p in cors_raw.split(',') if p.strip()]
        if not origins:
            errors.append('CORS_ORIGINS 不能为空')
        elif any(not o.startswith(('http://', 'https://')) for o in origins):
            errors.append('CORS_ORIGINS 每项必须以 http:// 或 https:// 开头')

    private_key = str(env.get('PRIVATE_API_KEY', '')).strip()
    if not private_key:
        warnings.append(
            'PRIVATE_API_KEY 当前为空：确定性匹配/自评/台账/日历/手动导入可正常使用，'
            'LLM 生成解读与政策问答将显式返回 503，请按需补填后 force-recreate app。'
        )

    seed_demo = str(env.get('SEED_DEMO_DATA', '0')).strip().lower()
    if seed_demo in _TRUTHY:
        warnings.append('SEED_DEMO_DATA=1：初始化时会写入演示企业「北京双湃智安」，正式客户环境建议设 0。')

    return errors, warnings


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description='策衡生产环境安全预检（零明文输出）')
    parser.add_argument('--env-file', type=str, default=None, help='待校验的 .env 文件路径')
    args = parser.parse_args(argv)

    if args.env_file:
        env_path = Path(args.env_file)
        if not env_path.is_file():
            sys.stdout.write(json.dumps({
                'ok': False,
                'errors': [f'环境文件不存在：{env_path}'],
                'warnings': [],
            }, ensure_ascii=False, indent=2) + '\n')
            return 1
        env_map = parse_env_file(env_path)
    else:
        env_map = dict(os.environ)

    errors, warnings = validate_prod_env(env_map)
    report = {
        'ok': len(errors) == 0,
        'errors': errors,
        'warnings': warnings,
    }
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return 0 if not errors else 1


if __name__ == '__main__':
    raise SystemExit(main())
