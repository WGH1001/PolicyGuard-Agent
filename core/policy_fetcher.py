# -*- coding: utf-8 -*-
"""C9.6a · 共享官方政策抓取、列表链接解析、多格式抽取与确定性元数据提取引擎。

铁律：
1. 严禁绕过反爬/验证码，仅安全抓取 *.gov.cn 官方渠道并做结构化降级告警；
2. 文本抽取复用 core/text_normalize.py::extract_text_bj27；文本型 PDF < 20 字判为扫描件拦截；
3. 本模块严禁 print() 输出或调用大模型。
"""
from __future__ import annotations

from datetime import date
from html.parser import HTMLParser
import re
from typing import Any, Callable, Optional
from urllib.parse import urljoin, urlparse

from core.source_guard import SourceGuardError, safe_fetch_url, validate_source_url
from core.text_normalize import (
    FACT_TOKENS,
    _decode_bytes_bj27,
    extract_text_bj27,
    sha256_bytes,
    sha256_text,
)

_SKIP_ASSET_EXTS = (
    '.jpg', '.jpeg', '.png', '.gif', '.svg', '.webp', '.ico', '.bmp',
    '.css', '.js', '.json', '.xml', '.zip', '.rar', '.7z', '.tar', '.gz',
    '.xls', '.xlsx', '.ppt', '.pptx', '.mp4', '.mp3', '.wav', '.apk', '.exe',
)
_POLICY_LINK_EXTS = ('.html', '.htm', '.shtml', '.pdf', '.docx', '.txt')
_IGNORE_ANCHOR_EXACT = frozenset({
    '首页', '上一页', '下一页', '末页', '尾页', '返回', '关闭', '打印',
    '登录', '注册', '更多', 'more', '>>', '<<', '>', '<',
})

_ANTI_BOT_RE = re.compile(
    r'(?:验证码|安全验证|访问过于频繁|人机验证|滑块验证|请求被拦截|请开启\s*javascript|'
    r'just a moment|enable javascript|access denied|cloudflare|waf\s*block|bot\s*check)',
    re.IGNORECASE,
)
_JS_REDIRECT_RE = re.compile(
    r'(?:http-equiv\s*=\s*["\']?refresh|window\.location(?:\.href)?\s*=|location\.replace\s*\()',
    re.IGNORECASE,
)
_TITLE_RE = re.compile(r'<title[^>]*>([\s\S]*?)</title>', re.IGNORECASE)
_H1_RE = re.compile(r'<h1[^>]*>([\s\S]*?)</h1>', re.IGNORECASE)
_TAG_STRIP_RE = re.compile(r'<[^>]+>')
_SITE_SUFFIX_RE = re.compile(
    r'[\s\-_|—]+(?:首都之窗|中国政府网|中华人民共和国[\u4e00-\u9fff]+|北京市[\u4e00-\u9fff]+'
    r'|辽宁省[\u4e00-\u9fff]+|沈阳市[\u4e00-\u9fff]+'
    r'|[\u4e00-\u9fff]{2,20}(?:人民政府|政务服务网|政府门户网站|门户网站|政务公开|政策法规)'
    r'|政务公开|政策法规|门户网站).*$'
)
_INDEX_PAGE_TITLES = frozenset({
    '政务公开', '政策文件', '其他政策文件', '通知公告', '政策法规', '政府信息公开',
    '信息公开', '规范性文件', '部门文件', '政策解读', '工作动态', '专栏首页',
    '法规文件', '文件通知', '政策列表', '首页',
})
_SUBSTANTIVE_POLICY_MARKERS = (
    '第一条', '一、', '（一）', '各有关单位', '现印发', '印发给你们',
    '申报条件', '申报指南', '申报时间', '补贴标准', '资助金额',
)
_ISSUER_RE = re.compile(r'(?:发文机关|发布机构|发布单位)\s*[:：]\s*([^\n\r|；;]{2,64})')
_PUB_DATE_HINT_RE = re.compile(
    r'(?:发布日期|成文日期|印发日期|发布时间)\s*[:：]?\s*(\d{4}[-./年]\d{1,2}[-./月]\d{1,2}日?)'
)
_DEADLINE_HINT_RE = re.compile(
    r'(?:申报截止|受理截止|截止日期|截止时间|截至)\s*[:：]?\s*(\d{4}[-./年]\d{1,2}[-./月]\d{1,2}日?)'
)
_GENERIC_DATE_RE = re.compile(r'(20\d{2})[-./年](\d{1,2})[-./月](\d{1,2})日?')


class _LinkExtractParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._cur_href: Optional[str] = None
        self._cur_parts: list[str] = []
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t in ('script', 'style', 'noscript'):
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t == 'a':
            href = ''
            for k, v in attrs:
                if k.lower() == 'href' and v:
                    href = v.strip()
                    break
            self._cur_href = href or None
            self._cur_parts = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ('script', 'style', 'noscript') and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t == 'a' and self._cur_href is not None:
            txt = re.sub(r'\s+', ' ', ''.join(self._cur_parts)).strip()
            self.links.append((self._cur_href, txt))
            self._cur_href = None
            self._cur_parts = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and self._cur_href is not None:
            self._cur_parts.append(data)


def _norm_iso_date(raw: str) -> Optional[str]:
    m = _GENERIC_DATE_RE.search(raw or '')
    if not m:
        return None
    try:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return date(y, mo, d).isoformat()
    except ValueError:
        return None


def extract_channel_links(
    html_bytes: bytes,
    base_url: str,
    *,
    link_pattern: Optional[str] = None,
    limit: int = 20,
) -> list[dict[str, str]]:
    """从官方栏目列表页 HTML 安全提取候选政策详情链接（自动过滤非官方域名与非正文资源）。"""
    if not html_bytes:
        return []
    html_text = _decode_bytes_bj27(html_bytes)
    parser = _LinkExtractParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:
        return []

    pat = re.compile(link_pattern, re.IGNORECASE) if (link_pattern and link_pattern.strip()) else None
    base_norm = base_url.split('#', 1)[0].rstrip('/')
    results: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    for raw_href, anchor_txt in parser.links:
        if not raw_href or raw_href.startswith(('#', 'javascript:', 'mailto:', 'tel:')):
            continue
        abs_url = urljoin(base_url, raw_href).split('#', 1)[0].strip()
        if not abs_url or abs_url.rstrip('/') == base_norm:
            continue
        if abs_url in seen_urls:
            continue
        if anchor_txt in _IGNORE_ANCHOR_EXACT:
            continue

        path_low = (urlparse(abs_url).path or '').lower()
        if any(path_low.endswith(ext) for ext in _SKIP_ASSET_EXTS):
            continue
        if pat is not None and not pat.search(abs_url):
            continue
        has_known_ext = any(path_low.endswith(ext) for ext in _POLICY_LINK_EXTS)
        if not has_known_ext and len(anchor_txt) < 6:
            continue

        try:
            safe_url = validate_source_url(abs_url)
        except SourceGuardError:
            continue

        seen_urls.add(safe_url)
        results.append({'url': safe_url, 'anchor_text': anchor_txt[:256]})
        if len(results) >= max(1, int(limit)):
            break

    return results


def detect_anti_bot_or_empty(
    raw_bytes: bytes,
    extracted_text: str,
    ext: str,
    http_status: Optional[int] = None,
) -> Optional[tuple[str, str]]:
    """识别反爬拦截、JS 跳转、空正文或扫描件 PDF，返回 (verification_status, reason) 或 None。"""
    if http_status in (403, 429):
        return 'anti_bot', f'源站返回 HTTP {http_status}（疑似反爬或限流）'

    clean_txt = (extracted_text or '').strip()
    norm_ext = (ext or '').lower()

    if norm_ext == '.pdf':
        if len(clean_txt) < 20:
            return (
                'parse_failed',
                'scanned_pdf_unsupported: PDF 抽取正文不足 20 字（疑似扫描件或图片型 PDF，暂不支持 OCR）',
            )
        return None

    if norm_ext in ('.html', '.htm'):
        raw_head = _decode_bytes_bj27(raw_bytes[:16384]) if raw_bytes else ''
        if len(clean_txt) < 300 and (_ANTI_BOT_RE.search(clean_txt) or _ANTI_BOT_RE.search(raw_head)):
            return 'anti_bot', '页面命中验证码/WAF/反爬拦截特征'
        if len(clean_txt) < 120:
            if _JS_REDIRECT_RE.search(raw_head):
                return 'anti_bot', '页面正文不足 120 字且含 JS/Meta 跳转特征，无法直抓正文'
            if len(clean_txt) < 20:
                return 'parse_failed', 'extracted_text_too_short: 抽取正文不足 20 字'
            return 'anti_bot', '抽取正文不足 120 字，疑似反爬占位页或动态渲染页'
        return None

    if len(clean_txt) < 20:
        return 'parse_failed', 'extracted_text_too_short: 抽取到的政策正文不足 20 字'
    return None


def extract_policy_metadata(
    raw_bytes: bytes,
    extracted_text: str,
    ext: str,
    *,
    anchor_text: str = '',
    default_region_code: Optional[str] = None,
    default_region_name: Optional[str] = None,
    default_policy_type: Optional[str] = None,
) -> dict[str, Any]:
    """从抓取内容确定性初提取标题、文号、发文机关、日期与默认地区/类型。"""
    norm_ext = (ext or '').lower()
    title = ''
    if norm_ext in ('.html', '.htm') and raw_bytes:
        html_head = _decode_bytes_bj27(raw_bytes[:32768])
        m_h1 = _H1_RE.search(html_head)
        if m_h1:
            cand = re.sub(r'\s+', ' ', _TAG_STRIP_RE.sub('', m_h1.group(1))).strip()
            if len(cand) >= 4:
                title = cand
        if not title:
            m_t = _TITLE_RE.search(html_head)
            if m_t:
                cand = re.sub(r'\s+', ' ', _TAG_STRIP_RE.sub('', m_t.group(1))).strip()
                cand = _SITE_SUFFIX_RE.sub('', cand).strip()
                if len(cand) >= 4:
                    title = cand

    if not title and anchor_text and len(anchor_text.strip()) >= 4:
        title = anchor_text.strip()
    if not title and extracted_text:
        for ln in extracted_text.splitlines():
            clean_ln = ln.strip()
            if len(clean_ln) >= 4:
                title = clean_ln[:200]
                break
    title = title[:500] if title else '未命名官方政策'

    doc_match = FACT_TOKENS['document_no'].search(extracted_text or '')
    document_no = re.sub(r'\s+', '', doc_match.group(0))[:120] if doc_match else None

    issuer_match = _ISSUER_RE.search((extracted_text or '')[:3000])
    issuer = issuer_match.group(1).strip()[:250] if issuer_match else None

    pub_at: Optional[str] = None
    pub_m = _PUB_DATE_HINT_RE.search((extracted_text or '')[:4000])
    if pub_m:
        pub_at = _norm_iso_date(pub_m.group(1))
    if pub_at is None:
        pub_at = _norm_iso_date((extracted_text or '')[:800])

    deadline: Optional[str] = None
    dl_m = _DEADLINE_HINT_RE.search(extracted_text or '')
    if dl_m:
        deadline = _norm_iso_date(dl_m.group(1))

    return {
        'title': title,
        'issuer': issuer,
        'document_no': document_no,
        'published_at': pub_at,
        'deadline': deadline,
        'region_code': default_region_code,
        'region_name': default_region_name,
        'policy_type': default_policy_type,
    }


def _validate_file_magic(raw_bytes: bytes, ext: str) -> Optional[str]:
    """校验 PDF/DOCX 字节魔数，阻止伪装 HTML 错误页流入正文解析器。"""
    norm_ext = (ext or '').lower()
    if norm_ext == '.pdf':
        if raw_bytes.lstrip()[:5] != b'%PDF-':
            return 'invalid_file_magic: PDF 文件头不符合 %PDF- 规范（疑似错误页面或伪装文件）'
    elif norm_ext == '.docx':
        if raw_bytes[:4] != b'PK\x03\x04':
            return 'invalid_file_magic: DOCX 文件头不符合 ZIP 魔数规范（疑似错误页面或伪装文件）'
    return None


def _is_index_page(raw_bytes: bytes, ext: str, meta: dict[str, Any], extracted_text: str) -> bool:
    """确定性识别疑似政务栏目导航/索引页（非具体政策正文）。"""
    if (ext or '').lower() not in ('.html', '.htm'):
        return False
    if meta.get('document_no'):
        return False
    body = extracted_text or ''
    if any(mk in body for mk in _SUBSTANTIVE_POLICY_MARKERS):
        return False

    candidates: list[str] = []
    meta_title = str(meta.get('title') or '').strip()
    if meta_title:
        candidates.append(_SITE_SUFFIX_RE.sub('', meta_title).strip())
    if raw_bytes:
        html_head = _decode_bytes_bj27(raw_bytes[:32768])
        for pat in (_H1_RE, _TITLE_RE):
            m = pat.search(html_head)
            if m:
                raw_t = re.sub(r'\s+', ' ', _TAG_STRIP_RE.sub('', m.group(1))).strip()
                cleaned_t = _SITE_SUFFIX_RE.sub('', raw_t).strip()
                if cleaned_t:
                    candidates.append(cleaned_t)
    return any(c in _INDEX_PAGE_TITLES for c in candidates if c)


def fetch_and_extract_policy(
    url: str,
    *,
    anchor_text: str = '',
    default_region_code: Optional[str] = None,
    default_region_name: Optional[str] = None,
    default_policy_type: Optional[str] = None,
    timeout: float = 15.0,
    resolver: Optional[Callable[[str], list[str]]] = None,
    http_client_factory: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    """单篇官方 URL 安全抓取 + 正文抽取 + 反爬/扫描件检查 + 确定性元数据预填。"""
    fetched = safe_fetch_url(
        url,
        timeout=timeout,
        resolver=resolver,
        http_client_factory=http_client_factory,
    )
    if not fetched['ok']:
        st = fetched['status']
        if st in ('fake_ip', 'ssrf_blocked', 'anti_bot', 'unreachable', 'unsupported_mime'):
            v_status = st
        else:
            v_status = 'parse_failed' if st in ('empty_body', 'too_large') else 'unreachable'
        return {
            'ok': False,
            'verification_status': v_status,
            'verification_error': fetched['error'],
            'http_status': fetched['http_status'],
            'source_url': url,
            'final_url': fetched['final_url'],
            'raw_ext': fetched.get('ext') or '',
            'raw_bytes': b'',
            'extracted_text': '',
            'extracted_preview': '',
            'file_sha256': None,
            'text_sha256': None,
            'metadata': {},
        }

    raw_bytes: bytes = fetched['raw_bytes']
    ext: str = fetched['ext'] or '.html'
    magic_err = _validate_file_magic(raw_bytes, ext)
    if magic_err is not None:
        return {
            'ok': False,
            'verification_status': 'parse_failed',
            'verification_error': magic_err,
            'http_status': fetched['http_status'],
            'source_url': url,
            'final_url': fetched['final_url'],
            'raw_ext': ext,
            'raw_bytes': b'',
            'extracted_text': '',
            'extracted_preview': '',
            'file_sha256': None,
            'text_sha256': None,
            'metadata': {},
        }

    try:
        extracted = extract_text_bj27(raw_bytes, ext)
    except Exception as exc:
        return {
            'ok': False,
            'verification_status': 'parse_failed',
            'verification_error': f'正文解析失败：{type(exc).__name__}',
            'http_status': fetched['http_status'],
            'source_url': url,
            'final_url': fetched['final_url'],
            'raw_ext': ext,
            'raw_bytes': b'',
            'extracted_text': '',
            'extracted_preview': '',
            'file_sha256': None,
            'text_sha256': None,
            'metadata': {},
        }

    bad = detect_anti_bot_or_empty(raw_bytes, extracted, ext, fetched['http_status'])
    if bad is not None:
        v_status, v_err = bad
        return {
            'ok': False,
            'verification_status': v_status,
            'verification_error': v_err,
            'http_status': fetched['http_status'],
            'source_url': url,
            'final_url': fetched['final_url'],
            'raw_ext': ext,
            'raw_bytes': b'',
            'extracted_text': '',
            'extracted_preview': '',
            'file_sha256': None,
            'text_sha256': None,
            'metadata': {},
        }

    file_sha = sha256_bytes(raw_bytes)
    text_sha = sha256_text(extracted)
    meta = extract_policy_metadata(
        raw_bytes,
        extracted,
        ext,
        anchor_text=anchor_text,
        default_region_code=default_region_code,
        default_region_name=default_region_name,
        default_policy_type=default_policy_type,
    )
    if _is_index_page(raw_bytes, ext, meta, extracted):
        return {
            'ok': False,
            'verification_status': 'parse_failed',
            'verification_error': 'index_page_rejected: 疑似政务栏目导航/索引页，非具体政策正文',
            'http_status': fetched['http_status'],
            'source_url': url,
            'final_url': fetched['final_url'],
            'raw_ext': ext,
            'raw_bytes': b'',
            'extracted_text': '',
            'extracted_preview': '',
            'file_sha256': None,
            'text_sha256': None,
            'metadata': {},
        }
    clean_preview = re.sub(r'\n{3,}', '\n\n', (extracted or '')).strip()[:1500]
    return {
        'ok': True,
        'verification_status': 'verified',
        'verification_error': None,
        'http_status': fetched['http_status'],
        'source_url': url,
        'final_url': fetched['final_url'],
        'raw_ext': ext,
        'raw_bytes': raw_bytes,
        'extracted_text': extracted,
        'extracted_preview': clean_preview,
        'file_sha256': file_sha,
        'text_sha256': text_sha,
        'metadata': meta,
    }
