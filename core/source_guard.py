# -*- coding: utf-8 -*-
"""C3 · 官方来源域名白名单、SSRF / TUN Fake-IP 防护、防重定向绕过检查与条款切分。

红线：
1. 仅允许登记受控官方/科研渠道域名（.gov.cn / .edu.cn / .org.cn / .ac.cn），拒绝商业聚合平台与公众号；
2. 禁止 IP 字面量、localhost、*.local 与私网/回环/链路本地/保留地址段；
3. HTTP 连通检查强制 trust_env=False + follow_redirects=False（逐跳重验）；
4. 识别 TUN Fake-IP（198.18.0.0/15）并提示检查 fake-ip-filter；
5. 本模块严禁向标准输出打印调试信息。
"""
from __future__ import annotations

import ipaddress
import re
import socket
from typing import Any, Callable, Optional
from urllib.parse import urljoin, urlparse

import httpx

ALLOWED_DOMAIN_SUFFIXES: tuple[str, ...] = ('.gov.cn', '.edu.cn', '.org.cn', '.ac.cn')

BLOCKED_DOMAINS: tuple[str, ...] = (
    'chacewang.com',
    'weixin.qq.com',
    'mp.weixin.qq.com',
    'zhihu.com',
    'baidu.com',
    'toutiao.com',
    'sohu.com',
    '163.com',
    'sina.com.cn',
)

FAKE_IP_NETWORK = ipaddress.ip_network('198.18.0.0/15')

_PRIVATE_NETWORKS = (
    ipaddress.ip_network('0.0.0.0/8'),
    ipaddress.ip_network('10.0.0.0/8'),
    ipaddress.ip_network('100.64.0.0/10'),
    ipaddress.ip_network('127.0.0.0/8'),
    ipaddress.ip_network('169.254.0.0/16'),
    ipaddress.ip_network('172.16.0.0/12'),
    ipaddress.ip_network('192.168.0.0/16'),
    ipaddress.ip_network('::1/128'),
    ipaddress.ip_network('fc00::/7'),
    ipaddress.ip_network('fe80::/10'),
)

_CLAUSE_NO_RE = re.compile(r'^(第[一二三四五六七八九十百千万0-9]+[条章节款])')

PUBLIC_LOGIN_WALL_MESSAGE = (
    '该页面受登录或反爬限制无法直抓，请上传该网站导出的公开简介 PDF/Word 或直接粘贴简介文本'
)

_PUBLIC_LOGIN_WALL_DOMAINS: tuple[str, ...] = (
    'qcc.com',
    'qichacha.com',
    'tianyancha.com',
    'qixin.com',
    'aiqicha.baidu.com',
    'gsxt.gov.cn',
    'linkedin.com',
    'zhihu.com',
    'weibo.com',
    'mp.weixin.qq.com',
)

_PUBLIC_LOGIN_WALL_RE = re.compile(
    r'(?:请先登录|扫码登录|账号密码登录|手机验证码登录|立即登录|登录后查看|'
    r'滑动验证|滑块验证|人机验证|安全验证|访问过于频繁|请求被拦截|'
    r'just a moment|cloudflare|captcha|verify you are human|access denied|waf\s*block)',
    re.IGNORECASE,
)
_PUBLIC_DOC_EXTS = ('.html', '.htm', '.shtml', '.txt', '.md', '.pdf', '.docx')


class SourceGuardError(Exception):
    """官方来源 URL 安全校验异常（携带稳定错误码）。"""

    def __init__(self, status_code: int, code: str, message: str):
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(message)


def _is_ip_literal(host: str) -> bool:
    cleaned = host.strip('[]')
    try:
        ipaddress.ip_address(cleaned)
        return True
    except ValueError:
        return False


def _matches_domain(host: str, domain: str) -> bool:
    h = host.lower().rstrip('.')
    d = domain.lower().rstrip('.')
    return h == d or h.endswith('.' + d)


def validate_source_url(url: str) -> str:
    """校验来源 URL：阻断 SSRF / IP / 内网地址与非官方商业域名。"""
    if not isinstance(url, str) or not url.strip():
        raise SourceGuardError(422, 'unsafe_source_url', '来源 URL 不能为空')
    cleaned = url.strip()
    if any(ch in cleaned for ch in ('\r', '\n', '\t', ' ', '\x00')):
        raise SourceGuardError(422, 'unsafe_source_url', '来源 URL 包含非法空白或控制字符')

    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or '').lower()
    if scheme not in ('http', 'https'):
        raise SourceGuardError(422, 'unsafe_source_url', '来源 URL 仅允许 http:// 或 https:// 协议')
    if parsed.username is not None or parsed.password is not None:
        raise SourceGuardError(422, 'unsafe_source_url', '来源 URL 不允许携带账号凭据信息')

    host = (parsed.hostname or '').strip().lower().rstrip('.')
    if not host:
        raise SourceGuardError(422, 'unsafe_source_url', '来源 URL 缺少有效域名')

    if host == 'localhost' or host.endswith('.local') or host.endswith('.internal'):
        raise SourceGuardError(422, 'unsafe_source_url', f'禁止访问本地或内网域名：{host}')

    if _is_ip_literal(host):
        raise SourceGuardError(422, 'unsafe_source_url', f'禁止使用 IP 字面量作为官方来源地址：{host}')

    for blocked in BLOCKED_DOMAINS:
        if _matches_domain(host, blocked):
            raise SourceGuardError(
                422,
                'unofficial_source_domain',
                f'禁止登记第三方商业聚合平台或公众号域名：{host}',
            )

    if not any(host.endswith(suffix) for suffix in ALLOWED_DOMAIN_SUFFIXES):
        allowed_desc = '、'.join(ALLOWED_DOMAIN_SUFFIXES)
        raise SourceGuardError(
            422,
            'unofficial_source_domain',
            f'仅允许登记官方受控域名（{allowed_desc}），当前域名不合规：{host}',
        )

    return cleaned


def _default_dns_resolver(hostname: str) -> list[str]:
    infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    ips: list[str] = []
    seen: set[str] = set()
    for info in infos:
        addr = info[4][0]
        if addr not in seen:
            seen.add(addr)
            ips.append(addr)
    return ips


def check_host_dns(
    hostname: str,
    *,
    resolver: Optional[Callable[[str], list[str]]] = None,
) -> tuple[str, Optional[str]]:
    """解析域名并拦截 TUN Fake-IP（198.18.0.0/15）与私网/保留地址。"""
    resolve_fn = resolver or _default_dns_resolver
    try:
        ips = resolve_fn(hostname)
    except Exception as exc:
        return 'unreachable', f'域名解析失败：{type(exc).__name__}'

    if not ips:
        return 'unreachable', '域名解析未返回有效 IP 地址'

    for raw_ip in ips:
        try:
            ip_obj = ipaddress.ip_address(str(raw_ip).strip())
        except ValueError:
            return 'ssrf_blocked', f'域名解析返回非法地址：{raw_ip}'

        if ip_obj.version == 4 and ip_obj in FAKE_IP_NETWORK:
            return (
                'fake_ip',
                '命中 TUN Fake-IP 网段 198.18.0.0/15，请检查代理软件 fake-ip-filter 配置后重试',
            )

        if any(ip_obj in net for net in _PRIVATE_NETWORKS) or ip_obj.is_loopback or ip_obj.is_private or ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
            return 'ssrf_blocked', f'域名解析命中非公网受限地址段（{ip_obj}），已阻断访问'

    return 'ok', None


def probe_source_url(
    url: str,
    *,
    timeout: float = 8.0,
    max_redirects: int = 3,
    resolver: Optional[Callable[[str], list[str]]] = None,
    http_client_factory: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    """安全探测官方来源 URL 连通性（强制 trust_env=False 与 follow_redirects=False）。"""
    try:
        current_url = validate_source_url(url)
    except SourceGuardError as exc:
        return {
            'ok': False,
            'status': 'ssrf_blocked',
            'error': exc.message,
            'http_status': None,
            'final_url': url,
        }

    client_factory = http_client_factory or httpx.Client
    headers = {'User-Agent': 'PolicyGuard-SourceCheck/1.0'}

    for _hop in range(max_redirects + 1):
        host = (urlparse(current_url).hostname or '').strip().lower()
        dns_status, dns_err = check_host_dns(host, resolver=resolver)
        if dns_status != 'ok':
            return {
                'ok': False,
                'status': dns_status,
                'error': dns_err,
                'http_status': None,
                'final_url': current_url,
            }

        try:
            with client_factory(
                trust_env=False,
                follow_redirects=False,
                timeout=timeout,
                headers=headers,
            ) as client:
                resp = client.get(current_url)
        except Exception as exc:
            return {
                'ok': False,
                'status': 'unreachable',
                'error': f'源站不可达或请求超时：{type(exc).__name__}',
                'http_status': None,
                'final_url': current_url,
            }

        code = int(getattr(resp, 'status_code', 0) or 0)
        if 200 <= code < 300:
            return {
                'ok': True,
                'status': 'ok',
                'error': None,
                'http_status': code,
                'final_url': current_url,
            }

        if code in (301, 302, 303, 307, 308):
            location = (resp.headers.get('location') or '').strip() if getattr(resp, 'headers', None) else ''
            if not location:
                return {
                    'ok': False,
                    'status': 'http_error',
                    'error': f'源站返回 HTTP {code} 但缺少重定向 Location',
                    'http_status': code,
                    'final_url': current_url,
                }
            next_url = urljoin(current_url, location)
            try:
                current_url = validate_source_url(next_url)
            except SourceGuardError as exc:
                return {
                    'ok': False,
                    'status': 'ssrf_blocked',
                    'error': f'重定向目标被安全拦截：{exc.message}',
                    'http_status': code,
                    'final_url': next_url,
                }
            continue

        return {
            'ok': False,
            'status': 'http_error',
            'error': f'源站返回异常状态码 HTTP {code}',
            'http_status': code,
            'final_url': current_url,
        }

    return {
        'ok': False,
        'status': 'http_error',
        'error': f'重定向次数超过上限（{max_redirects} 次）',
        'http_status': None,
        'final_url': current_url,
    }


_UNSUPPORTED_MIME_EXACT = frozenset({
    'application/zip',
    'application/x-zip-compressed',
    'application/x-rar-compressed',
    'application/vnd.rar',
    'application/x-7z-compressed',
    'application/gzip',
})
_UNSUPPORTED_MIME_PREFIXES = ('image/', 'video/', 'audio/')
_DOC_EXTS = ('.pdf', '.docx', '.txt', '.html', '.htm', '.shtml')


def _is_unsupported_mime(url: str, content_type: str) -> Optional[str]:
    ct = (content_type or '').split(';', 1)[0].strip().lower()
    if not ct:
        return None
    if ct.startswith(_UNSUPPORTED_MIME_PREFIXES) or ct in _UNSUPPORTED_MIME_EXACT:
        return f'非政策正文文件类型（{ct}），已拦截'
    path = (urlparse(url).path or '').lower()
    if ct == 'application/octet-stream' and not any(path.endswith(ext) for ext in _DOC_EXTS):
        return '非政策正文的二进制流响应，已拦截'
    return None


def _infer_fetch_ext(url: str, content_type: str) -> str:
    path = (urlparse(url).path or '').lower()
    for candidate_ext in ('.pdf', '.docx', '.txt', '.html', '.htm', '.shtml'):
        if path.endswith(candidate_ext):
            return '.html' if candidate_ext == '.shtml' else candidate_ext
    ct = (content_type or '').split(';', 1)[0].strip().lower()
    if ct == 'application/pdf':
        return '.pdf'
    if ct == 'application/vnd.openxmlformats-officedocument.wordprocessingml.document':
        return '.docx'
    if ct == 'text/plain':
        return '.txt'
    if ct in ('text/html', 'application/xhtml+xml'):
        return '.html'
    return '.html'


def _fetch_err(
    status: str,
    error: str,
    *,
    http_status: Optional[int] = None,
    final_url: str = '',
    content_type: str = '',
    ext: str = '',
) -> dict[str, Any]:
    return {
        'ok': False,
        'status': status,
        'error': error,
        'http_status': http_status,
        'final_url': final_url,
        'content_type': content_type,
        'ext': ext,
        'raw_bytes': b'',
    }


def _inspect_fetch_response(
    current_url: str,
    resp: Any,
    max_bytes: int,
) -> tuple[str, Any]:
    """统一校验响应状态码、重定向、非文档 MIME 与 Content-Length。"""
    code = int(getattr(resp, 'status_code', 0) or 0)
    resp_headers = getattr(resp, 'headers', None) or {}
    if code in (301, 302, 303, 307, 308):
        location = str(resp_headers.get('location') or resp_headers.get('Location') or '').strip()
        if not location:
            return 'done', _fetch_err(
                'http_error',
                f'源站返回 HTTP {code} 但缺少重定向 Location',
                http_status=code,
                final_url=current_url,
            )
        next_url = urljoin(current_url, location)
        try:
            validated_next = validate_source_url(next_url)
        except SourceGuardError as exc:
            return 'done', _fetch_err(
                'ssrf_blocked',
                f'重定向目标被安全拦截：{exc.message}',
                http_status=code,
                final_url=next_url,
            )
        return 'redirect', validated_next

    content_type = str(resp_headers.get('content-type') or resp_headers.get('Content-Type') or '').strip()
    if code in (403, 429):
        return 'done', _fetch_err(
            'anti_bot',
            f'源站返回 HTTP {code}（疑似反爬拦截或访问受限）',
            http_status=code,
            final_url=current_url,
            content_type=content_type,
            ext=_infer_fetch_ext(current_url, content_type),
        )

    if not (200 <= code < 300):
        return 'done', _fetch_err(
            'http_error',
            f'源站返回异常状态码 HTTP {code}',
            http_status=code,
            final_url=current_url,
            content_type=content_type,
            ext=_infer_fetch_ext(current_url, content_type),
        )

    bad_mime = _is_unsupported_mime(current_url, content_type)
    if bad_mime:
        return 'done', _fetch_err(
            'unsupported_mime',
            bad_mime,
            http_status=code,
            final_url=current_url,
            content_type=content_type,
            ext='',
        )

    raw_cl = resp_headers.get('content-length') or resp_headers.get('Content-Length')
    if raw_cl is not None:
        try:
            if int(str(raw_cl).strip()) > max_bytes:
                return 'done', _fetch_err(
                    'too_large',
                    f'响应体积超过 {max_bytes // (1024 * 1024)} MB 上限',
                    http_status=code,
                    final_url=current_url,
                    content_type=content_type,
                    ext=_infer_fetch_ext(current_url, content_type),
                )
        except ValueError:
            pass

    return 'read', (code, content_type)


def safe_fetch_url(
    url: str,
    *,
    timeout: float = 15.0,
    max_bytes: int = 10 * 1024 * 1024,
    max_redirects: int = 3,
    resolver: Optional[Callable[[str], list[str]]] = None,
    http_client_factory: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    """C9.6a/C9.6b · 逐跳防 SSRF/Fake-IP 安全流式抓取官方原文字节（trust_env=False + follow_redirects=False）。"""
    try:
        current_url = validate_source_url(url)
    except SourceGuardError as exc:
        return _fetch_err('ssrf_blocked', exc.message, final_url=url)

    client_factory = http_client_factory or httpx.Client
    headers = {
        'User-Agent': (
            'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
            'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36'
        ),
        'Accept': 'text/html,application/xhtml+xml,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain;q=0.9,*/*;q=0.8',
    }

    for _hop in range(max_redirects + 1):
        host = (urlparse(current_url).hostname or '').strip().lower()
        dns_status, dns_err = check_host_dns(host, resolver=resolver)
        if dns_status != 'ok':
            return _fetch_err(dns_status, dns_err or 'DNS 解析异常', final_url=current_url)

        code = 0
        content_type = ''
        raw_bytes = b''
        redirect_next: Optional[str] = None
        try:
            with client_factory(
                trust_env=False,
                follow_redirects=False,
                timeout=timeout,
                headers=headers,
            ) as client:
                stream_fn = getattr(client, 'stream', None)
                if callable(stream_fn):
                    with stream_fn('GET', current_url) as resp:
                        action, payload = _inspect_fetch_response(current_url, resp, max_bytes)
                        if action == 'done':
                            return payload
                        if action == 'redirect':
                            redirect_next = payload
                        else:
                            code, content_type = payload
                            chunks: list[bytes] = []
                            total = 0
                            for chunk in resp.iter_bytes():
                                if not chunk:
                                    continue
                                total += len(chunk)
                                if total > max_bytes:
                                    return _fetch_err(
                                        'too_large',
                                        f'下载内容超过 {max_bytes // (1024 * 1024)} MB 上限',
                                        http_status=code,
                                        final_url=current_url,
                                        content_type=content_type,
                                        ext=_infer_fetch_ext(current_url, content_type),
                                    )
                                chunks.append(chunk)
                            raw_bytes = b''.join(chunks)
                else:
                    # 兼容未实现 stream() 的离线测试 Mock 客户端
                    resp = client.get(current_url)
                    action, payload = _inspect_fetch_response(current_url, resp, max_bytes)
                    if action == 'done':
                        return payload
                    if action == 'redirect':
                        redirect_next = payload
                    else:
                        code, content_type = payload
                        raw_bytes = bytes(getattr(resp, 'content', b'') or b'')
                        if len(raw_bytes) > max_bytes:
                            return _fetch_err(
                                'too_large',
                                f'下载内容超过 {max_bytes // (1024 * 1024)} MB 上限',
                                http_status=code,
                                final_url=current_url,
                                content_type=content_type,
                                ext=_infer_fetch_ext(current_url, content_type),
                            )
        except Exception as exc:
            return _fetch_err(
                'unreachable',
                f'源站不可达或请求超时：{type(exc).__name__}',
                final_url=current_url,
            )

        if redirect_next is not None:
            current_url = redirect_next
            continue

        ext = _infer_fetch_ext(current_url, content_type)
        if not raw_bytes:
            return _fetch_err(
                'empty_body',
                '源站返回空响应体',
                http_status=code,
                final_url=current_url,
                content_type=content_type,
                ext=ext,
            )

        return {
            'ok': True,
            'status': 'ok',
            'error': None,
            'http_status': code,
            'final_url': current_url,
            'content_type': content_type,
            'ext': ext,
            'raw_bytes': raw_bytes,
        }

    return _fetch_err(
        'http_error',
        f'重定向次数超过上限（{max_redirects} 次）',
        final_url=current_url,
    )


def _is_login_wall_host(host: str) -> bool:
    h = (host or '').strip().lower().rstrip('.')
    return any(_matches_domain(h, dom) for dom in _PUBLIC_LOGIN_WALL_DOMAINS)


def validate_public_http_url(url: str) -> str:
    """C9.19 · 校验企业官网或高校主页公网 HTTP(S) URL（防 SSRF，不限制 .gov.cn）。"""
    if not isinstance(url, str) or not url.strip():
        raise SourceGuardError(422, 'unsafe_public_url', '官网或主页链接不能为空')
    cleaned = url.strip()
    if any(ch in cleaned for ch in ('\r', '\n', '\t', ' ', '\x00')):
        raise SourceGuardError(422, 'unsafe_public_url', '链接包含非法空白或控制字符')

    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or '').lower()
    if scheme not in ('http', 'https'):
        raise SourceGuardError(422, 'unsafe_public_url', '链接仅允许 http:// 或 https:// 协议')
    if parsed.username is not None or parsed.password is not None:
        raise SourceGuardError(422, 'unsafe_public_url', '链接不允许携带账号凭据信息')

    host = (parsed.hostname or '').strip().lower().rstrip('.')
    if not host:
        raise SourceGuardError(422, 'unsafe_public_url', '链接缺少有效域名')
    if (
        host == 'localhost'
        or host.endswith('.localhost')
        or host.endswith('.local')
        or host.endswith('.internal')
        or '.' not in host
    ):
        raise SourceGuardError(422, 'unsafe_public_url', f'禁止访问本地或内网主机名：{host}')
    if _is_ip_literal(host):
        raise SourceGuardError(422, 'unsafe_public_url', f'禁止直接访问 IP 字面量地址：{host}')
    return cleaned


def _infer_public_ext(url: str, content_type: str) -> str:
    path = (urlparse(url).path or '').lower()
    for candidate_ext in _PUBLIC_DOC_EXTS:
        if path.endswith(candidate_ext):
            return '.html' if candidate_ext == '.shtml' else candidate_ext
    ct = (content_type or '').split(';', 1)[0].strip().lower()
    if ct == 'application/pdf':
        return '.pdf'
    if ct == 'application/vnd.openxmlformats-officedocument.wordprocessingml.document':
        return '.docx'
    if ct in ('text/plain', 'text/markdown'):
        return '.txt'
    return '.html'


def _extract_public_html_title(raw_bytes: bytes) -> Optional[str]:
    from core.text_normalize import _decode_bytes_bj27

    head = _decode_bytes_bj27(raw_bytes[:32768])
    for pat in (r'<h1[^>]*>([\s\S]*?)</h1>', r'<title[^>]*>([\s\S]*?)</title>'):
        m = re.search(pat, head, re.IGNORECASE)
        if m:
            txt = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', m.group(1))).strip()
            if len(txt) >= 2:
                return txt[:200]
    return None


def _inspect_public_response(
    current_url: str,
    resp: Any,
    max_bytes: int,
) -> tuple[str, Any]:
    code = int(getattr(resp, 'status_code', 0) or 0)
    resp_headers = getattr(resp, 'headers', None) or {}
    if code in (301, 302, 303, 307, 308):
        location = str(resp_headers.get('location') or resp_headers.get('Location') or '').strip()
        if not location:
            return 'done', _fetch_err(
                'http_error',
                f'源站返回 HTTP {code} 但缺少重定向 Location',
                http_status=code,
                final_url=current_url,
            )
        next_url = urljoin(current_url, location)
        try:
            validated_next = validate_public_http_url(next_url)
        except SourceGuardError as exc:
            return 'done', _fetch_err(
                'ssrf_blocked',
                f'重定向目标被安全拦截：{exc.message}',
                http_status=code,
                final_url=next_url,
            )
        next_host = (urlparse(validated_next).hostname or '').strip().lower()
        if _is_login_wall_host(next_host):
            return 'done', _fetch_err(
                'login_wall',
                PUBLIC_LOGIN_WALL_MESSAGE,
                http_status=code,
                final_url=validated_next,
            )
        return 'redirect', validated_next

    content_type = str(resp_headers.get('content-type') or resp_headers.get('Content-Type') or '').strip()
    if code in (401, 403, 429):
        return 'done', _fetch_err(
            'login_wall',
            PUBLIC_LOGIN_WALL_MESSAGE,
            http_status=code,
            final_url=current_url,
            content_type=content_type,
            ext=_infer_public_ext(current_url, content_type),
        )
    if not (200 <= code < 300):
        return 'done', _fetch_err(
            'http_error',
            f'页面访问失败（HTTP {code}），请确认链接可公开访问或改用上传简介文件/粘贴简介文本',
            http_status=code,
            final_url=current_url,
            content_type=content_type,
            ext=_infer_public_ext(current_url, content_type),
        )

    bad_mime = _is_unsupported_mime(current_url, content_type)
    if bad_mime:
        return 'done', _fetch_err(
            'unsupported_mime',
            f'目标链接不是可解析的公开网页或文档（{content_type or "unknown"}）',
            http_status=code,
            final_url=current_url,
            content_type=content_type,
            ext='',
        )

    raw_cl = resp_headers.get('content-length') or resp_headers.get('Content-Length')
    if raw_cl is not None:
        try:
            if int(str(raw_cl).strip()) > max_bytes:
                return 'done', _fetch_err(
                    'too_large',
                    f'网页或文档体积超过 {max_bytes // (1024 * 1024)} MB 上限',
                    http_status=code,
                    final_url=current_url,
                    content_type=content_type,
                    ext=_infer_public_ext(current_url, content_type),
                )
        except ValueError:
            pass

    return 'read', (code, content_type)


def safe_fetch_public_url(
    url: str,
    *,
    max_bytes: int = 5 * 1024 * 1024,
    timeout: float = 15.0,
    max_redirects: int = 3,
    resolver: Optional[Callable[[str], list[str]]] = None,
    http_client_factory: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    """C9.19 · 安全抓取公开企业官网/高校主页（逐跳防 SSRF/Fake-IP + 登录墙识别）。"""
    from core.text_normalize import _decode_bytes_bj27, extract_text_bj27

    try:
        current_url = validate_public_http_url(url)
    except SourceGuardError as exc:
        err = _fetch_err('ssrf_blocked', exc.message, final_url=url)
        err['text'] = ''
        err['page_title'] = None
        return err

    init_host = (urlparse(current_url).hostname or '').strip().lower()
    if _is_login_wall_host(init_host):
        err = _fetch_err('login_wall', PUBLIC_LOGIN_WALL_MESSAGE, final_url=current_url)
        err['text'] = ''
        err['page_title'] = None
        return err

    client_factory = http_client_factory or httpx.Client
    headers = {
        'User-Agent': (
            'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
            'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36'
        ),
        'Accept': 'text/html,application/xhtml+xml,text/plain,application/pdf;q=0.9,*/*;q=0.8',
    }

    for _hop in range(max_redirects + 1):
        host = (urlparse(current_url).hostname or '').strip().lower()
        if _is_login_wall_host(host):
            err = _fetch_err('login_wall', PUBLIC_LOGIN_WALL_MESSAGE, final_url=current_url)
            err['text'] = ''
            err['page_title'] = None
            return err

        dns_status, dns_err = check_host_dns(host, resolver=resolver)
        if dns_status != 'ok':
            err = _fetch_err(dns_status, dns_err or 'DNS 解析异常', final_url=current_url)
            err['text'] = ''
            err['page_title'] = None
            return err

        code = 0
        content_type = ''
        raw_bytes = b''
        redirect_next: Optional[str] = None
        try:
            with client_factory(
                trust_env=False,
                follow_redirects=False,
                timeout=timeout,
                headers=headers,
            ) as client:
                stream_fn = getattr(client, 'stream', None)
                if callable(stream_fn):
                    with stream_fn('GET', current_url) as resp:
                        action, payload = _inspect_public_response(current_url, resp, max_bytes)
                        if action == 'done':
                            payload['text'] = ''
                            payload['page_title'] = None
                            return payload
                        if action == 'redirect':
                            redirect_next = payload
                        else:
                            code, content_type = payload
                            chunks: list[bytes] = []
                            total = 0
                            for chunk in resp.iter_bytes():
                                if not chunk:
                                    continue
                                total += len(chunk)
                                if total > max_bytes:
                                    err = _fetch_err(
                                        'too_large',
                                        f'下载内容超过 {max_bytes // (1024 * 1024)} MB 上限',
                                        http_status=code,
                                        final_url=current_url,
                                        content_type=content_type,
                                        ext=_infer_public_ext(current_url, content_type),
                                    )
                                    err['text'] = ''
                                    err['page_title'] = None
                                    return err
                                chunks.append(chunk)
                            raw_bytes = b''.join(chunks)
                else:
                    resp = client.get(current_url)
                    action, payload = _inspect_public_response(current_url, resp, max_bytes)
                    if action == 'done':
                        payload['text'] = ''
                        payload['page_title'] = None
                        return payload
                    if action == 'redirect':
                        redirect_next = payload
                    else:
                        code, content_type = payload
                        raw_bytes = bytes(getattr(resp, 'content', b'') or b'')
                        if len(raw_bytes) > max_bytes:
                            err = _fetch_err(
                                'too_large',
                                f'下载内容超过 {max_bytes // (1024 * 1024)} MB 上限',
                                http_status=code,
                                final_url=current_url,
                                content_type=content_type,
                                ext=_infer_public_ext(current_url, content_type),
                            )
                            err['text'] = ''
                            err['page_title'] = None
                            return err
        except Exception as exc:
            err = _fetch_err(
                'unreachable',
                f'页面不可达或请求超时（{type(exc).__name__}），请检查链接或改用上传简介文件/粘贴简介文本',
                final_url=current_url,
            )
            err['text'] = ''
            err['page_title'] = None
            return err

        if redirect_next is not None:
            current_url = redirect_next
            continue

        ext = _infer_public_ext(current_url, content_type)
        if not raw_bytes:
            err = _fetch_err(
                'empty_body',
                '页面返回空内容，请改用上传公开简介文件或直接粘贴简介文本',
                http_status=code,
                final_url=current_url,
                content_type=content_type,
                ext=ext,
            )
            err['text'] = ''
            err['page_title'] = None
            return err

        page_title: Optional[str] = None
        if ext in ('.html', '.htm'):
            page_title = _extract_public_html_title(raw_bytes)

        try:
            extracted = extract_text_bj27(raw_bytes, ext).strip()
        except Exception as exc:
            err = _fetch_err(
                'parse_failed',
                f'网页内容解析失败：{type(exc).__name__}',
                http_status=code,
                final_url=current_url,
                content_type=content_type,
                ext=ext,
            )
            err['text'] = ''
            err['page_title'] = page_title
            return err

        raw_head = _decode_bytes_bj27(raw_bytes[:16384]) if ext in ('.html', '.htm') else ''
        if len(extracted) < 600 and (_PUBLIC_LOGIN_WALL_RE.search(extracted) or _PUBLIC_LOGIN_WALL_RE.search(raw_head)):
            err = _fetch_err(
                'login_wall',
                PUBLIC_LOGIN_WALL_MESSAGE,
                http_status=code,
                final_url=current_url,
                content_type=content_type,
                ext=ext,
            )
            err['text'] = ''
            err['page_title'] = page_title
            return err

        if len(extracted) < 10:
            err = _fetch_err(
                'empty_body',
                '未能从该网页提取到有效公开正文，请上传公开简介 PDF/Word 或直接粘贴简介文本',
                http_status=code,
                final_url=current_url,
                content_type=content_type,
                ext=ext,
            )
            err['text'] = ''
            err['page_title'] = page_title
            return err

        return {
            'ok': True,
            'status': 'ok',
            'error': None,
            'http_status': code,
            'final_url': current_url,
            'content_type': content_type,
            'ext': ext,
            'raw_bytes': raw_bytes,
            'text': extracted,
            'page_title': page_title,
        }

    err = _fetch_err(
        'http_error',
        f'重定向次数超过上限（{max_redirects} 次）',
        final_url=current_url,
    )
    err['text'] = ''
    err['page_title'] = None
    return err


def split_text_into_clauses(extracted_text: str) -> list[dict[str, Any]]:
    """确定性切分条款坐标，严格保证 extracted_text[char_start:char_end] == text。"""
    clauses: list[dict[str, Any]] = []
    if not extracted_text:
        return clauses

    seq = 0
    for match in re.finditer(r'[^\n]+', extracted_text):
        raw_seg = match.group(0)
        lstrip_len = len(raw_seg) - len(raw_seg.lstrip())
        rstrip_len = len(raw_seg) - len(raw_seg.rstrip())
        start = match.start() + lstrip_len
        end = match.end() - rstrip_len
        if end <= start:
            continue
        seg = extracted_text[start:end]
        seq += 1
        no_match = _CLAUSE_NO_RE.match(seg)
        clause_no = no_match.group(1) if no_match else f'段{seq}'
        clauses.append({
            'seq': seq,
            'clause_no': clause_no,
            'char_start': start,
            'char_end': end,
            'text': seg,
        })
    return clauses
