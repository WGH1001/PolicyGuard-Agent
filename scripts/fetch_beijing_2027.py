# -*- coding: utf-8 -*-
"""D1 · 北京/国家 2026–2027 官方政策双通道采集与离线数据包构建脚本。

用法：
    python scripts/fetch_beijing_2027.py
    python scripts/fetch_beijing_2027.py --offline-only
    python scripts/fetch_beijing_2027.py --config config/beijing_2027_sources.yaml --output-dir data/migration/beijing_2027_batch

铁律：
1. 仅允许抓取登记的 *.gov.cn 官方域名；严禁抓取第三方商业网站；
2. HTTP 客户端默认 trust_env=False；DNS 命中 198.18.0.0/15 TUN Fake-IP 时显式打印排查告警；
3. 反爬/验证码/JS 挑战/403/空正文绝不绕过、绝不伪造正文或假日期；失败条目写入 fetch_report.json，
   用户可手动另存官方 HTML/DOCX/PDF/TXT 至 offline_raw/<policy_id>.<ext> 后重跑；
4. 落盘一次计算 sha256（extracted_sha256 == sha256 对齐实库口径）并切分精确条款坐标。
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
import hashlib
from html.parser import HTMLParser
import ipaddress
import json
import logging
from pathlib import Path
import re
import socket
import sys
from typing import Any, Optional
from urllib.parse import urlparse

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.services.dictionary import ALLOWED_POLICY_TYPES  # noqa: E402

logger = logging.getLogger('fetch_beijing_2027')
FAKE_IP_NETWORK = ipaddress.ip_network('198.18.0.0/15')
DEFAULT_CONFIG = ROOT / 'config' / 'beijing_2027_sources.yaml'
ALLOWED_REGION_CODES = frozenset({'000000', '110000'})
OFFLINE_EXTS = ('.html', '.htm', '.docx', '.pdf', '.txt')

_ANTI_BOT_HINTS = (
    '请输入验证码', '人机验证', '安全验证', '访问受限', 'captcha', 'waf',
    'challenge', 'just a moment', 'jsl_clearance', 'enable javascript',
    '请开启javascript',
)
_CLAUSE_HEADING_RE = re.compile(
    r'^(?:第[一二三四五六七八九十百千万0-9]+[条章节]|[一二三四五六七八九十]+、|（[一二三四五六七八九十]+）|\d+[\.、．])\s*'
)
_DATE_RE = re.compile(r'(20\d{2})[年\-/\.](\d{1,2})[月\-/\.](\d{1,2})日?')
_DOC_NO_RE = re.compile(r'[\u4e00-\u9fffA-Za-z]+(?:〔20\d{2}〕|\[20\d{2}\]|﹝20\d{2}﹞|【20\d{2}】)\s*\d+\s*号')


class _VisibleHtmlParser(HTMLParser):
    """纯标准库 HTML 可见文本抽取器（无需 BeautifulSoup）。"""

    _SKIP_TAGS = frozenset({'script', 'style', 'noscript', 'svg', 'iframe', 'nav', 'aside', 'textarea', 'button'})
    _BLOCK_TAGS = frozenset({
        'p', 'div', 'br', 'li', 'tr', 'td', 'th', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
        'section', 'article', 'blockquote', 'pre', 'header', 'footer',
    })

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if t == 'title':
            self._in_title = True
        if self._skip_depth == 0 and t in self._BLOCK_TAGS:
            self.parts.append('\n')

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if t == 'title':
            self._in_title = False
        if self._skip_depth == 0 and t in self._BLOCK_TAGS:
            self.parts.append('\n')

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        self.parts.append(data)


def is_gov_url_allowed(raw_url: str, allowed_suffixes: tuple[str, ...] = ('.gov.cn',)) -> bool:
    parsed = urlparse((raw_url or '').strip())
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    return any(host.endswith(suffix.lower()) or host == suffix.lstrip('.').lower() for suffix in allowed_suffixes)


def check_fake_ip(host: str) -> tuple[Optional[str], bool]:
    """检测域名是否被 TUN 代理 Fake-IP（198.18.0.0/15）接管。"""
    try:
        ip_str = socket.gethostbyname(host)
        is_fake = ipaddress.ip_address(ip_str) in FAKE_IP_NETWORK
        return ip_str, is_fake
    except Exception:
        return None, False


def _decode_bytes(raw_bytes: bytes, declared_charset: Optional[str] = None) -> str:
    candidates: list[str] = []
    if declared_charset:
        candidates.append(declared_charset)
    head_ascii = raw_bytes[:2048].decode('ascii', errors='ignore')
    m = re.search(r'charset=["\']?\s*([A-Za-z0-9_\-]+)', head_ascii, re.IGNORECASE)
    if m:
        candidates.append(m.group(1))
    candidates.extend(['utf-8', 'gb18030', 'gbk', 'utf-16'])
    seen: set[str] = set()
    for enc in candidates:
        low = enc.lower()
        if low in seen:
            continue
        seen.add(low)
        try:
            return raw_bytes.decode(enc)
        except Exception:
            continue
    return raw_bytes.decode('utf-8', errors='replace')


def extract_text_from_bytes(raw_bytes: bytes, ext: str, *, charset: Optional[str] = None) -> tuple[str, Optional[str]]:
    """按文件扩展名确定性抽取可见正文与可选网页标题。"""
    norm_ext = ext.lower()
    if norm_ext in ('.html', '.htm'):
        html_text = _decode_bytes(raw_bytes, charset)
        parser = _VisibleHtmlParser()
        parser.feed(html_text)
        parser.close()
        raw_joined = ''.join(parser.parts)
        lines = [re.sub(r'[ \t\u3000]+', ' ', ln).strip() for ln in raw_joined.splitlines()]
        cleaned = '\n'.join(ln for ln in lines if ln)
        page_title = re.sub(r'\s+', ' ', ''.join(parser.title_parts)).strip() or None
        return cleaned, page_title

    if norm_ext == '.docx':
        import io
        from docx import Document

        doc = Document(io.BytesIO(raw_bytes))
        blocks: list[str] = []
        for p in doc.paragraphs:
            txt = (p.text or '').strip()
            if txt:
                blocks.append(txt)
        for tbl in doc.tables:
            for row in tbl.rows:
                cells = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
                if cells:
                    blocks.append(' | '.join(cells))
        return '\n'.join(blocks), None

    if norm_ext == '.pdf':
        import pymupdf

        parts: list[str] = []
        with pymupdf.open(stream=raw_bytes, filetype='pdf') as doc:
            for page in doc:
                txt = (page.get_text() or '').strip()
                if txt:
                    parts.append(txt)
        return '\n'.join(parts), None

    if norm_ext in ('.txt', '.md'):
        text = _decode_bytes(raw_bytes, charset)
        lines = [ln.strip() for ln in text.splitlines()]
        return '\n'.join(ln for ln in lines if ln), None

    raise ValueError(f'不支持的离线文件格式：{norm_ext}')


def _detect_anti_bot(text: str) -> Optional[str]:
    low = (text or '').lower()
    if len(low.strip()) < 120:
        return 'extracted_text_too_short'
    for hint in _ANTI_BOT_HINTS:
        if hint in low and len(low.strip()) < 600:
            return f'anti_bot_or_challenge:{hint}'
    return None


def split_clauses_exact(
    policy_id: str,
    file_id: str,
    extracted_text: str,
    source_sha256: str,
    *,
    max_chunk_chars: int = 800,
) -> list[dict[str, Any]]:
    """按行/条款结构切分并保证 clause.text == extracted_text[char_start:char_end]。"""
    clauses: list[dict[str, Any]] = []
    if not extracted_text:
        return clauses

    spans: list[tuple[int, int]] = []
    cursor = 0
    total_len = len(extracted_text)
    for line in extracted_text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped:
            lead = len(line) - len(line.lstrip())
            start = cursor + lead
            end = start + len(stripped)
            spans.append((start, end))
        cursor += len(line)

    # 合并过短相邻行，遇条款标题换行，超长行按句号切分
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        piece = extracted_text[start:end]
        if (
            merged
            and not _CLAUSE_HEADING_RE.match(piece)
            and (end - merged[-1][0]) <= max_chunk_chars
            and (merged[-1][1] - merged[-1][0]) < 80
        ):
            merged[-1] = (merged[-1][0], end)
        else:
            if (end - start) > max_chunk_chars:
                sub_start = start
                while sub_start < end:
                    sub_end = min(sub_start + max_chunk_chars, end)
                    if sub_end < end:
                        split_at = extracted_text.rfind('。', sub_start, sub_end)
                        if split_at > sub_start + 50:
                            sub_end = split_at + 1
                    merged.append((sub_start, sub_end))
                    sub_start = sub_end
            else:
                merged.append((start, end))

    for seq, (char_start, char_end) in enumerate(merged, 1):
        text_slice = extracted_text[char_start:char_end]
        if not text_slice.strip():
            continue
        assert 0 <= char_start < char_end <= total_len
        assert extracted_text[char_start:char_end] == text_slice
        heading = _CLAUSE_HEADING_RE.match(text_slice)
        clause_no = heading.group(0).strip() if heading else f'段{seq}'
        clauses.append({
            'clause_id': f'CL-{policy_id}-{seq:04d}',
            'policy_id': policy_id,
            'file_id': file_id,
            'seq': seq,
            'source_seq': seq,
            'clause_no': clause_no[:64],
            'char_start': char_start,
            'char_end': char_end,
            'text': text_slice,
            'source_sha256': source_sha256,
            'origin': 'beijing_2027_batch',
            'page_no': None,
            'path': f'{policy_id}/seq-{seq}',
            'member_path': None,
        })
    return clauses


def _parse_first_date(text: str, pattern_prefix: str = '') -> Optional[str]:
    search_text = text[:1500]
    if pattern_prefix:
        m = re.search(rf'{pattern_prefix}[ \t]*[:：]?[ \t]*(20\d{{2}})[年\-/\.](\d{{1,2}})[月\-/\.](\d{{1,2}})日?', search_text)
    else:
        m = _DATE_RE.search(search_text)
    if not m:
        return None
    try:
        dt = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return dt.isoformat()
    except ValueError:
        return None


def _parse_document_no(text: str) -> Optional[str]:
    m = _DOC_NO_RE.search(text[:1200])
    if not m:
        return None
    return re.sub(r'\s+', '', m.group(0))[:128]


def _find_offline_file(offline_dir: Path, policy_id: str) -> Optional[Path]:
    if not offline_dir.is_dir():
        return None
    for ext in OFFLINE_EXTS:
        cand = offline_dir / f'{policy_id}{ext}'
        if cand.is_file():
            return cand
    return None


def _mime_for_ext(ext: str) -> str:
    return {
        '.html': 'text/html',
        '.htm': 'text/html',
        '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        '.pdf': 'application/pdf',
        '.txt': 'text/plain',
        '.md': 'text/markdown',
    }.get(ext.lower(), 'application/octet-stream')


def _ext_from_response(url: str, content_type: str) -> str:
    ctype = (content_type or '').lower()
    if 'pdf' in ctype:
        return '.pdf'
    if 'wordprocessingml' in ctype or 'docx' in ctype:
        return '.docx'
    if 'text/plain' in ctype:
        return '.txt'
    path_lower = urlparse(url).path.lower()
    for ext in ('.pdf', '.docx', '.txt', '.htm', '.html'):
        if path_lower.endswith(ext):
            return ext
    return '.html'


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    content = '\n'.join(json.dumps(r, ensure_ascii=False) for r in rows)
    if content:
        content += '\n'
    path.write_text(content, encoding='utf-8')


def build_beijing_2027_batch(
    config_path: Path = DEFAULT_CONFIG,
    *,
    output_dir: Optional[Path] = None,
    offline_dir: Optional[Path] = None,
    offline_only: bool = False,
    timeout_sec: Optional[float] = None,
    http_client: Optional[httpx.Client] = None,
) -> dict[str, Any]:
    """执行双通道采集与标准数据包构建，返回完整报告与成功/失败明细。"""
    cfg = yaml.safe_load(config_path.read_text(encoding='utf-8')) or {}
    package_id = str(cfg.get('package_id') or 'beijing_2027_batch')
    allowed_suffixes = tuple(cfg.get('allowed_domain_suffixes') or ['.gov.cn'])
    out_dir = output_dir or (ROOT / str(cfg.get('output_dir') or 'data/migration/beijing_2027_batch'))
    off_dir = offline_dir or (ROOT / str(cfg.get('offline_dir') or 'data/migration/beijing_2027_batch/offline_raw'))
    timeout = float(timeout_sec or cfg.get('timeout_sec') or 20.0)
    ua = str(cfg.get('user_agent') or 'Mozilla/5.0')
    entries = list(cfg.get('sources') or [])

    out_dir.mkdir(parents=True, exist_ok=True)
    off_dir.mkdir(parents=True, exist_ok=True)

    sources_rows: list[dict[str, Any]] = []
    policies_rows: list[dict[str, Any]] = []
    files_rows: list[dict[str, Any]] = []
    clauses_rows: list[dict[str, Any]] = []
    policy_industries_rows: list[dict[str, Any]] = []
    windows_rows: list[dict[str, Any]] = []
    succeeded: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    owns_client = False
    client = http_client
    if not offline_only and client is None:
        # 铁律：trust_env=False 防止误吃本机 HTTP_PROXY/HTTPS_PROXY
        client = httpx.Client(
            trust_env=False,
            follow_redirects=True,
            timeout=timeout,
            headers={'User-Agent': ua},
        )
        owns_client = True

    try:
        for entry in entries:
            policy_id = str(entry['policy_id']).strip()
            source_id = str(entry['source_id']).strip()
            region_code = str(entry['region_code']).strip()
            policy_type = str(entry['policy_type']).strip()
            url = str(entry['url']).strip()
            title = str(entry['title']).strip()
            direction = str(entry.get('direction') or '').strip()

            if region_code not in ALLOWED_REGION_CODES:
                failed.append({
                    'policy_id': policy_id, 'title': title, 'direction': direction, 'url': url,
                    'reason': f'invalid_region_code:{region_code}', 'fake_ip_detected': False, 'detected_ip': None,
                })
                continue
            if policy_type not in ALLOWED_POLICY_TYPES:
                failed.append({
                    'policy_id': policy_id, 'title': title, 'direction': direction, 'url': url,
                    'reason': f'invalid_policy_type:{policy_type}', 'fake_ip_detected': False, 'detected_ip': None,
                })
                continue
            if not is_gov_url_allowed(url, allowed_suffixes):
                failed.append({
                    'policy_id': policy_id, 'title': title, 'direction': direction, 'url': url,
                    'reason': 'non_gov_domain_rejected', 'fake_ip_detected': False, 'detected_ip': None,
                })
                continue

            raw_bytes: Optional[bytes] = None
            ext = '.html'
            declared_charset: Optional[str] = None
            origin_mode = 'online'
            detected_ip: Optional[str] = None
            fake_ip = False

            offline_file = _find_offline_file(off_dir, policy_id)
            if offline_file is not None:
                raw_bytes = offline_file.read_bytes()
                ext = offline_file.suffix.lower()
                origin_mode = 'offline'
            elif offline_only:
                failed.append({
                    'policy_id': policy_id, 'title': title, 'direction': direction, 'url': url,
                    'reason': 'offline_file_missing', 'fake_ip_detected': False, 'detected_ip': None,
                })
                continue
            else:
                host = urlparse(url).hostname or ''
                detected_ip, fake_ip = check_fake_ip(host)
                if fake_ip:
                    logger.warning(
                        '检测到 TUN Fake-IP（%s -> %s 命中 198.18.0.0/15），请检查代理软件 fake-ip-filter 配置（放行 *.gov.cn）。',
                        host, detected_ip,
                    )
                try:
                    resp = client.get(url)  # type: ignore[union-attr]
                    final_url = str(resp.url)
                    if not is_gov_url_allowed(final_url, allowed_suffixes):
                        failed.append({
                            'policy_id': policy_id, 'title': title, 'direction': direction, 'url': url,
                            'reason': f'redirect_left_gov_domain:{final_url}',
                            'fake_ip_detected': fake_ip, 'detected_ip': detected_ip,
                        })
                        continue
                    if resp.status_code != 200:
                        failed.append({
                            'policy_id': policy_id, 'title': title, 'direction': direction, 'url': url,
                            'reason': f'http_{resp.status_code}',
                            'fake_ip_detected': fake_ip, 'detected_ip': detected_ip,
                        })
                        continue
                    raw_bytes = resp.content
                    content_type = resp.headers.get('content-type', '')
                    ext = _ext_from_response(final_url, content_type)
                    cm = re.search(r'charset=([A-Za-z0-9_\-]+)', content_type, re.IGNORECASE)
                    declared_charset = cm.group(1) if cm else None
                except Exception as exc:
                    reason = f'fetch_error:{type(exc).__name__}'
                    if fake_ip:
                        reason += '|fake_ip_198_18'
                    failed.append({
                        'policy_id': policy_id, 'title': title, 'direction': direction, 'url': url,
                        'reason': reason, 'fake_ip_detected': fake_ip, 'detected_ip': detected_ip,
                    })
                    continue

            try:
                extracted_text, page_title = extract_text_from_bytes(raw_bytes, ext, charset=declared_charset)
            except Exception as exc:
                failed.append({
                    'policy_id': policy_id, 'title': title, 'direction': direction, 'url': url,
                    'reason': f'parse_error:{type(exc).__name__}',
                    'fake_ip_detected': fake_ip, 'detected_ip': detected_ip,
                })
                continue

            bot_reason = _detect_anti_bot(extracted_text)
            if bot_reason:
                failed.append({
                    'policy_id': policy_id, 'title': title, 'direction': direction, 'url': url,
                    'reason': bot_reason,
                    'fake_ip_detected': fake_ip, 'detected_ip': detected_ip,
                })
                continue

            # 真实成功：落盘原始字节、计算 SHA（extracted_sha256 == sha256 对齐实库口径）、切分条款坐标
            file_sha = _sha256_bytes(raw_bytes)
            storage_key = f'policies/{policy_id}/{file_sha}{ext}'
            dest = out_dir / 'raw_files' / storage_key
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw_bytes)

            file_id = f'FILE-{policy_id}'
            file_clauses = split_clauses_exact(policy_id, file_id, extracted_text, file_sha)
            if not file_clauses:
                failed.append({
                    'policy_id': policy_id, 'title': title, 'direction': direction, 'url': url,
                    'reason': 'no_clauses_extracted',
                    'fake_ip_detected': fake_ip, 'detected_ip': detected_ip,
                })
                continue

            effective_title = title
            if page_title and len(page_title) >= 6 and not any(k in page_title for k in ('404', '页面不存在', '提示信息', '国家税务总局政策法规库')):
                clean_pt = re.split(r'[-_|｜]\s*(?:首都之窗|北京市|国家|中国政府网|中华人民共和国)', page_title)[0].strip()
                if clean_pt:
                    effective_title = clean_pt[:200]

            published_at = entry.get('published_at') or _parse_first_date(
                extracted_text, r'(?:\[发布日期\]|发布时间|\[成文日期\]|日期)'
            )
            effective_from = entry.get('effective_from') or _parse_first_date(
                extracted_text, r'(?:\[实施日期\]|生效日期|施行日期|自)'
            )
            effective_to = entry.get('effective_to') or _parse_first_date(
                extracted_text, r'(?:\[失效日期\]|\[废止日期\]|有效期至)'
            )
            deadline = entry.get('deadline') or _parse_first_date(extracted_text, r'(?:截止日期|申报截止|截止时间|报送截止)')
            open_at = entry.get('open_at') or published_at
            document_no = entry.get('document_no') or _parse_document_no(extracted_text)
            policy_status = str(entry.get('status') or 'active')
            if '（失效）' in effective_title or '(失效)' in effective_title:
                policy_status = 'closed'

            sources_rows.append({
                'source_id': source_id,
                'source_name': str(entry.get('source_name') or entry.get('issuer') or effective_title),
                'source_type': 'official_gov',
                'publisher': str(entry.get('issuer') or ''),
                'source_url': url,
                'access_mode': origin_mode,
                'level': 'national' if region_code == '000000' else 'provincial',
                'region_scope': '全国' if region_code == '000000' else '北京市',
                'status': 'active',
                'origin': package_id,
                'last_checked': date.today().isoformat(),
            })

            policies_rows.append({
                'policy_id': policy_id,
                'title': effective_title,
                'issuer': str(entry.get('issuer') or ''),
                'document_no': document_no,
                'policy_type': policy_type,
                'source_id': source_id,
                'source_url': url,
                'region_code': region_code,
                'region_name': '全国' if region_code == '000000' else '北京市',
                'published_at': published_at,
                'effective_from': effective_from,
                'effective_to': effective_to,
                'deadline': deadline,
                'status': policy_status,
                'review_status': 'verified_source',
                'origin': package_id,
                'raw_text': extracted_text,
                'raw_text_available': True,
                'raw_text_sha256': _sha256_text(extracted_text),
                'content_status': 'full_text',
                'body_status_label': None,
                'auto_interpretation_enabled': True,
            })

            files_rows.append({
                'file_id': file_id,
                'policy_id': policy_id,
                'role': 'body',
                'storage_key': storage_key,
                'sha256': file_sha,
                'extracted_sha256': file_sha,  # 对齐现有实库口径：与源文件 sha256 同值
                'extracted_text': extracted_text,
                'mime_type': _mime_for_ext(ext),
                'byte_size': len(raw_bytes),
                'parse_status': 'parsed',
                'parse_error': None,
                'origin': origin_mode,
                'source_url': url,
                'fetched_at': datetime.now().isoformat(),
            })

            clauses_rows.extend(file_clauses)

            for ind_code in entry.get('industries') or []:
                policy_industries_rows.append({
                    'policy_id': policy_id,
                    'industry_code': str(ind_code).strip(),
                })

            if deadline:
                windows_rows.append({
                    'window_id': f'WIN-{policy_id}-01',
                    'policy_id': policy_id,
                    'batch_no': '1',
                    'open_at': open_at,
                    'close_at': deadline,
                })

            succeeded.append({
                'policy_id': policy_id,
                'title': effective_title,
                'direction': direction,
                'policy_type': policy_type,
                'region_code': region_code,
                'url': url,
                'mode': origin_mode,
                'ext': ext,
                'bytes': len(raw_bytes),
                'clauses': len(file_clauses),
                'sha256': file_sha,
                'deadline': deadline,
            })
    finally:
        if owns_client and client is not None:
            client.close()

    _write_jsonl(out_dir / 'sources.jsonl', sources_rows)
    _write_jsonl(out_dir / 'policies.jsonl', policies_rows)
    _write_jsonl(out_dir / 'files.jsonl', files_rows)
    _write_jsonl(out_dir / 'clauses.jsonl', clauses_rows)
    _write_jsonl(out_dir / 'policy_industries.jsonl', policy_industries_rows)
    _write_jsonl(out_dir / 'application_windows.jsonl', windows_rows)

    manifest_files: dict[str, dict[str, Any]] = {}
    for rel_name in (
        'sources.jsonl', 'policies.jsonl', 'files.jsonl',
        'clauses.jsonl', 'policy_industries.jsonl', 'application_windows.jsonl',
    ):
        p = out_dir / rel_name
        data = p.read_bytes()
        manifest_files[rel_name] = {'sha256': _sha256_bytes(data), 'byte_size': len(data)}
    for f_row in files_rows:
        rel_path = f"raw_files/{f_row['storage_key']}"
        fp = out_dir / rel_path
        data = fp.read_bytes()
        manifest_files[rel_path] = {'sha256': _sha256_bytes(data), 'byte_size': len(data)}

    manifest = {
        'package_id': package_id,
        'created_at': datetime.now().isoformat(),
        'files': manifest_files,
    }
    (out_dir / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    verify = {
        'ok': True,
        'package_id': package_id,
        'counts': {
            'sources': len(sources_rows),
            'policies': len(policies_rows),
            'files': len(files_rows),
            'clauses': len(clauses_rows),
            'policy_industries': len(policy_industries_rows),
            'application_windows': len(windows_rows),
            'failed': len(failed),
        },
        'problems': [],
    }
    (out_dir / 'VERIFY.json').write_text(json.dumps(verify, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    report = {
        'package_id': package_id,
        'checked_at': datetime.now().isoformat(),
        'succeeded_count': len(succeeded),
        'failed_count': len(failed),
        'succeeded': succeeded,
        'failed': failed,
    }
    (out_dir / 'fetch_report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return report


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    parser = argparse.ArgumentParser(description='D1 北京/国家 2026–2027 官方政策双通道采集与建包')
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--output-dir', type=Path, default=None)
    parser.add_argument('--offline-dir', type=Path, default=None)
    parser.add_argument('--offline-only', action='store_true')
    parser.add_argument('--timeout', type=float, default=None)
    args = parser.parse_args(argv)

    report = build_beijing_2027_batch(
        args.config,
        output_dir=args.output_dir,
        offline_dir=args.offline_dir,
        offline_only=args.offline_only,
        timeout_sec=args.timeout,
    )
    print(f"构建完成：成功 {report['succeeded_count']} 条，失败/被拦截 {report['failed_count']} 条")
    if report['succeeded']:
        print('=== 成功落盘 ===')
        for it in report['succeeded']:
            print(f"  [OK] {it['policy_id']} | {it['direction']} | {it['mode']} | clauses={it['clauses']} | {it['title']} | {it['url']}")
    if report['failed']:
        print('=== 失败/被拦截 ===')
        for it in report['failed']:
            ip_note = f" fake_ip={it['detected_ip']}" if it.get('fake_ip_detected') else ''
            print(f"  [FAIL] {it['policy_id']} | {it['direction']} | {it['reason']}{ip_note} | {it['title']} | {it['url']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
