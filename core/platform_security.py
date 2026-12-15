# -*- coding: utf-8 -*-
"""C8.5a · 离线安全能力与密码策略（零外部在线依赖）。

包含：
1. 纯 Python 确定性 SVG 一次性图形验证码（排除 0/O/1/I/l，有界字典 + IP 限流）；
2. 客户端 IP 提取与末段脱敏、Query 敏感键脱敏；
3. 内置《策衡用户服务协议与内网隐私保护条例》正文与版本号；
4. 统一密码复杂度校验（min_length 8..32，默认 8）与登录开关策略解析。
"""
from __future__ import annotations

import base64
from collections import OrderedDict, deque
import html
import ipaddress
import os
import secrets
import threading
import time
from typing import Mapping, Optional
from urllib.parse import parse_qsl, urlencode

CAPTCHA_TTL_SECONDS = 180
CAPTCHA_MAX_ENTRIES = 2000
CAPTCHA_RATE_LIMIT_MAX = 30
CAPTCHA_RATE_LIMIT_WINDOW_SEC = 60
CAPTCHA_LENGTH = 4
# 排除 0 / O / 1 / I / L / l 等易混字符（大小写归一化后亦不含 0/o/1/i/l）
_CAPTCHA_ALPHABET = '23456789ABCDEFGHJKMNPQRSTUVWXYZ'

AGREEMENT_VERSION = '2026.12.v1'
AGREEMENT_TITLE = '策衡用户服务协议与内网隐私保护条例'
AGREEMENT_SECTIONS = [
    {
        'heading': '一、租户数据严格隔离',
        'body': (
            '企业画像、政策匹配结果、适用条件自评、关注台账、申报日历及问答记录均按所属租户'
            '严格隔离存储与访问；跨租户查询与越权访问将被系统自动阻断并留存审计记录。'
        ),
    },
    {
        'heading': '二、内网模型与数据不出域',
        'body': (
            '本平台智能能力仅调用公司批准的内网模型网关，启用内网主机白名单与出口敏感信息脱敏'
            '保护机制，业务数据及企业信息不出公司内网域；平台不采集财报原件、社保缴纳明细、'
            '员工花名册、审计报告或知识产权证书原件。'
        ),
    },
    {
        'heading': '三、预检口径与免责声明',
        'body': (
            '本平台提供的政策筛选、匹配分档、五段式解读、条款引用核验、适用条件自评及一页纸'
            '速递结果，均仅用于内部预检与参考，不构成官方申报资格认定，不承诺申报通过，'
            '亦不替代主管机关的正式审核意见。最终申报条件与受理安排以官方最新公告为准。'
        ),
    },
    {
        'heading': '四、账号与审计义务',
        'body': (
            '用户应妥善保管本人登录凭据，不得共享或转让账号。平台按安全合规要求记录关键业务'
            '操作、权限变更、复核审批及接口访问元信息（不含请求体、响应体及凭据明文），'
            '用于安全排查与合规审计。'
        ),
    },
]

_SENSITIVE_QUERY_KEYS = frozenset({
    'token',
    'ticket',
    'key',
    'api_key',
    'password',
    'secret',
    'captcha_code',
    'sig',
})

_TRUTHY_VALUES = frozenset({'1', 'true', 'yes', 'on'})

DEFAULT_PASSWORD_POLICY = {
    'min_length': 8,
    'require_upper': False,
    'require_lower': False,
    'require_digit': False,
    'require_special': False,
}

_lock = threading.Lock()
_captcha_store: OrderedDict[str, tuple[str, float]] = OrderedDict()
_ip_rate_buckets: dict[str, deque[float]] = {}


def reset_captcha_state() -> None:
    """清空进程内验证码存储与 IP 限流桶（供离线单测夹具隔离状态）。"""
    with _lock:
        _captcha_store.clear()
        _ip_rate_buckets.clear()


def _prune_expired_locked(now: float) -> None:
    expired_keys = [cid for cid, (_, exp) in _captcha_store.items() if exp <= now]
    for cid in expired_keys:
        _captcha_store.pop(cid, None)
    while len(_captcha_store) >= CAPTCHA_MAX_ENTRIES:
        _captcha_store.popitem(last=False)


def check_and_record_captcha_rate(client_ip: str) -> bool:
    """按 IP 做 30 次/分钟滑动窗口限流；允许返回 True，超限返回 False。"""
    key = (client_ip or 'unknown').strip()[:64] or 'unknown'
    now = time.monotonic()
    cutoff = now - CAPTCHA_RATE_LIMIT_WINDOW_SEC
    with _lock:
        if len(_ip_rate_buckets) > 4096:
            stale_ips = [
                ip for ip, dq in _ip_rate_buckets.items()
                if not dq or dq[-1] < cutoff
            ]
            for ip in stale_ips:
                _ip_rate_buckets.pop(ip, None)
        bucket = _ip_rate_buckets.get(key)
        if bucket is None:
            bucket = deque()
            _ip_rate_buckets[key] = bucket
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= CAPTCHA_RATE_LIMIT_MAX:
            return False
        bucket.append(now)
        return True


def _render_captcha_svg(code: str) -> str:
    width = 128
    height = 42
    palette = ('#1d4ed8', '#0f766e', '#334155', '#4338ca', '#0369a1')
    lines_svg = []
    for _ in range(5):
        x1 = secrets.randbelow(width)
        y1 = secrets.randbelow(height)
        x2 = secrets.randbelow(width)
        y2 = secrets.randbelow(height)
        color = palette[secrets.randbelow(len(palette))]
        lines_svg.append(
            f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" '
            f'stroke="{color}" stroke-opacity="0.28" stroke-width="1.3"/>'
        )
    dots_svg = []
    for _ in range(28):
        cx = secrets.randbelow(width)
        cy = secrets.randbelow(height)
        r = 1 + (secrets.randbelow(2) * 0.5)
        color = palette[secrets.randbelow(len(palette))]
        dots_svg.append(
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{color}" fill-opacity="0.32"/>'
        )
    chars_svg = []
    start_x = 18
    step_x = 26
    for idx, ch in enumerate(code):
        x = start_x + idx * step_x + (secrets.randbelow(5) - 2)
        y = 28 + (secrets.randbelow(5) - 2)
        rot = secrets.randbelow(31) - 15
        color = palette[secrets.randbelow(len(palette))]
        safe_ch = html.escape(ch)
        chars_svg.append(
            f'<text x="{x}" y="{y}" fill="{color}" font-size="22" font-weight="700" '
            f'font-family="monospace, sans-serif" '
            f'transform="rotate({rot} {x} {y})">{safe_ch}</text>'
        )
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">'
        f'<rect width="{width}" height="{height}" rx="6" fill="#f1f5f9"/>'
        + ''.join(lines_svg)
        + ''.join(dots_svg)
        + ''.join(chars_svg)
        + '</svg>'
    )
    return svg


def issue_captcha() -> dict:
    """签发一次性 SVG 图形验证码（不依赖外网字体或图像处理库）。"""
    code = ''.join(secrets.choice(_CAPTCHA_ALPHABET) for _ in range(CAPTCHA_LENGTH))
    captcha_id = secrets.token_urlsafe(16)
    now = time.monotonic()
    with _lock:
        _prune_expired_locked(now)
        _captcha_store[captcha_id] = (code.lower(), now + CAPTCHA_TTL_SECONDS)
    svg_bytes = _render_captcha_svg(code).encode('utf-8')
    data_url = 'data:image/svg+xml;base64,' + base64.b64encode(svg_bytes).decode('ascii')
    return {
        'captcha_id': captcha_id,
        'image_data_url': data_url,
        'expires_in_sec': CAPTCHA_TTL_SECONDS,
    }


def verify_captcha(captcha_id: Optional[str], captcha_code: Optional[str]) -> bool:
    """一次性消费校验验证码（忽略大小写，防重放）。"""
    if not isinstance(captcha_id, str) or not captcha_id.strip():
        return False
    cid = captcha_id.strip()
    now = time.monotonic()
    with _lock:
        entry = _captcha_store.pop(cid, None)
    if entry is None:
        return False
    expected_lower, expires_at = entry
    if expires_at <= now:
        return False
    if not isinstance(captcha_code, str) or not captcha_code.strip():
        return False
    return secrets.compare_digest(captcha_code.strip().lower(), expected_lower)


def get_agreement_payload() -> dict:
    """返回内置用户服务协议与内网隐私保护条例全文。"""
    return {
        'version': AGREEMENT_VERSION,
        'title': AGREEMENT_TITLE,
        'sections': list(AGREEMENT_SECTIONS),
    }


def extract_client_ip(headers: Mapping[str, str], fallback_host: Optional[str] = None) -> str:
    """优先取可信反代首跳 X-Forwarded-For，否则回落直连地址。"""
    xff = ''
    for k, v in headers.items():
        if k.lower() == 'x-forwarded-for':
            xff = str(v or '')
            break
    if xff.strip():
        first_hop = xff.split(',', 1)[0].strip()
        if first_hop:
            return first_hop[:64]
    return (fallback_host or 'unknown').strip()[:64] or 'unknown'


def mask_ip(raw_ip: Optional[str]) -> str:
    """来源 IP 末段脱敏（IPv4: a.b.c.*；IPv6: 前 4 段 + ::*）。"""
    if not raw_ip:
        return ''
    candidate = str(raw_ip).strip()
    if not candidate or candidate == 'unknown':
        return ''
    try:
        addr = ipaddress.ip_address(candidate)
    except ValueError:
        return ''
    if isinstance(addr, ipaddress.IPv4Address):
        parts = str(addr).split('.')
        return f'{parts[0]}.{parts[1]}.{parts[2]}.*'
    groups = addr.exploded.split(':')
    return ':'.join(groups[:4]) + '::*'


def redact_query_string(raw_query: Optional[str], max_length: int = 512) -> str:
    """对 URL query 中敏感键的值做 *** 脱敏。"""
    if not raw_query:
        return ''
    text = str(raw_query).lstrip('?')
    if not text:
        return ''
    pairs = parse_qsl(text, keep_blank_values=True)
    if not pairs:
        return ''
    sanitized = []
    for k, v in pairs:
        if k.strip().lower() in _SENSITIVE_QUERY_KEYS:
            sanitized.append((k, '***'))
        else:
            sanitized.append((k, v))
    encoded = urlencode(sanitized, doseq=True)
    return encoded[:max_length]


def _env_flag(name: str, default: str = '0') -> bool:
    return os.environ.get(name, default).strip().lower() in _TRUTHY_VALUES


def normalize_password_policy(settings_row=None) -> dict:
    """从 platform_settings ORM 行或字典归一化密码复杂度策略。"""
    if settings_row is None:
        return dict(DEFAULT_PASSWORD_POLICY)

    def _get(field: str, short_field: str, fallback):
        if isinstance(settings_row, dict):
            if field in settings_row and settings_row.get(field) is not None:
                return settings_row.get(field)
            val = settings_row.get(short_field)
        else:
            val = getattr(settings_row, field, None)
            if val is None:
                val = getattr(settings_row, short_field, None)
        return fallback if val is None else val

    raw_min = _get('password_min_length', 'min_length', 8)
    try:
        min_len = int(raw_min)
    except (TypeError, ValueError):
        min_len = 8
    min_len = max(8, min(32, min_len))
    return {
        'min_length': min_len,
        'require_upper': bool(_get('password_require_upper', 'require_upper', False)),
        'require_lower': bool(_get('password_require_lower', 'require_lower', False)),
        'require_digit': bool(_get('password_require_digit', 'require_digit', False)),
        'require_special': bool(_get('password_require_special', 'require_special', False)),
    }


def resolve_effective_security_flags(settings_row=None) -> tuple[bool, bool]:
    """返回当前生效的 (captcha_required, agreement_required)。

    数据库字段为 None 时继承环境变量 LOGIN_CAPTCHA_REQUIRED / LOGIN_AGREEMENT_REQUIRED
    （代码缺省均为 '0'；容器 compose 与 .env.example 缺省为 '1'）。
    """
    cap_override = None
    agr_override = None
    if settings_row is not None:
        if isinstance(settings_row, dict):
            cap_override = settings_row.get('login_captcha_required')
            agr_override = settings_row.get('login_agreement_required')
        else:
            cap_override = getattr(settings_row, 'login_captcha_required', None)
            agr_override = getattr(settings_row, 'login_agreement_required', None)
    cap_eff = bool(cap_override) if cap_override is not None else _env_flag('LOGIN_CAPTCHA_REQUIRED', '0')
    agr_eff = bool(agr_override) if agr_override is not None else _env_flag('LOGIN_AGREEMENT_REQUIRED', '0')
    return cap_eff, agr_eff


def build_password_policy_hint(policy: Optional[dict] = None) -> str:
    """生成前后端一致的中文密码策略提示。"""
    p = normalize_password_policy(policy)
    parts = [f"长度至少 {p['min_length']} 位"]
    if p['require_upper']:
        parts.append('大写字母')
    if p['require_lower']:
        parts.append('小写字母')
    if p['require_digit']:
        parts.append('数字')
    if p['require_special']:
        parts.append('特殊字符')
    if len(parts) == 1:
        return parts[0]
    return f"{parts[0]}，且必须包含{'、'.join(parts[1:])}"


def validate_password_against_policy(
    raw_password: Optional[str],
    policy: Optional[dict] = None,
) -> tuple[bool, str, str]:
    """校验密码复杂度；返回 (is_valid, cleaned_password, error_message)。"""
    p = normalize_password_policy(policy)
    if not isinstance(raw_password, str):
        return False, '', '密码必须为字符串'
    pw = raw_password.strip()
    if not pw:
        return False, '', '密码不能为空'
    issues = []
    if len(pw) < p['min_length']:
        issues.append(f"长度不能少于 {p['min_length']} 位")
    if p['require_upper'] and not any(ch.isupper() for ch in pw):
        issues.append('需包含大写字母')
    if p['require_lower'] and not any(ch.islower() for ch in pw):
        issues.append('需包含小写字母')
    if p['require_digit'] and not any(ch.isdigit() for ch in pw):
        issues.append('需包含数字')
    if p['require_special'] and not any(not ch.isalnum() and not ch.isspace() for ch in pw):
        issues.append('需包含特殊字符')
    if issues:
        return False, pw, '密码不符合安全策略：' + '、'.join(issues)
    return True, pw, ''
