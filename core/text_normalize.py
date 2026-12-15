# -*- coding: utf-8 -*-
"""轻量文本规范化、版本哈希与事实 token 提取（C5）。

注意：本模块仅用于精确文本抽取/版本哈希/事实 token 提取，严禁用于模糊匹配放行。
"""
from __future__ import annotations

import hashlib
from html import escape
from html.parser import HTMLParser
import io
import re
from typing import Any, Optional
import zipfile

from lxml import etree as LET

# 事实 token 正则（对齐蓝本 §2.3）
FACT_TOKENS: dict[str, re.Pattern[str]] = {
    'date': re.compile(r'\d{4}(?:-\d{1,2}-\d{1,2}|年\d{1,2}月\d{1,2}日)'),
    'amount': re.compile(r'\d+(?:\.\d+)?(?:亿|万)?元'),
    'document_no': re.compile(
        r'[\u4e00-\u9fffA-Za-z]+(?:〔\d{4}〕|﹝\d{4}﹞|［\d{4}］|\[(?:\d{4})\]|【\d{4}】)\s*\d+\s*号'
    ),
}

_LEGACY_BLOCK_TAGS = frozenset({'p', 'div', 'br', 'li', 'tr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'td', 'th'})
_LEGACY_SKIP_TAGS = frozenset({'script', 'style', 'noscript', 'template'})

_BJ27_SKIP_TAGS = frozenset({'script', 'style', 'noscript', 'svg', 'iframe', 'nav', 'aside', 'textarea', 'button'})
_BJ27_BLOCK_TAGS = frozenset({
    'p', 'div', 'br', 'li', 'tr', 'td', 'th', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'section', 'article', 'blockquote', 'pre', 'header', 'footer',
})

_WORD_NS = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'


class _LegacyVisibleTextParser(HTMLParser):
    """对齐 pi_export_20261211 原始 HTML/TXT 抽取口径。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in _LEGACY_SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag in _LEGACY_BLOCK_TAGS:
            self.parts.append('\n')

    def handle_endtag(self, tag: str) -> None:
        if tag in _LEGACY_SKIP_TAGS and self.skip_depth:
            self.skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self.skip_depth and data.strip():
            self.parts.append(data.strip())


class _Bj27VisibleHtmlParser(HTMLParser):
    """对齐 beijing_2027_batch（scripts/fetch_beijing_2027.py）原始 HTML 抽取口径。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t in _BJ27_SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth == 0 and t in _BJ27_BLOCK_TAGS:
            self.parts.append('\n')

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _BJ27_SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth == 0 and t in _BJ27_BLOCK_TAGS:
            self.parts.append('\n')

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self.parts.append(data)


def normalize_html_legacy(raw_html: str) -> str:
    parser = _LegacyVisibleTextParser()
    parser.feed(raw_html)
    parser.close()
    joined = ' '.join(parser.parts)
    return '\n'.join(line.strip() for line in joined.splitlines() if line.strip())


def normalize_plain_legacy(value: str) -> str:
    if '\x00' in value:
        raise ValueError('nul_text')
    return normalize_html_legacy(escape(value))


def _decode_bytes_bj27(raw_bytes: bytes) -> str:
    candidates: list[str] = []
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


def extract_text_legacy(raw_bytes: bytes, ext: str) -> str:
    """按 pi_export_20261211 原始口径确定性重抽文本（用于检查 11 逐字比对）。"""
    norm_ext = (ext or '').lower()
    if norm_ext == '.txt':
        return normalize_plain_legacy(raw_bytes.decode('utf-8-sig'))
    if norm_ext in ('.html', '.htm'):
        return normalize_html_legacy(raw_bytes.decode('utf-8-sig'))
    if norm_ext == '.docx':
        xml_parser = LET.XMLParser(resolve_entities=False, no_network=True, recover=False)
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            doc_xml = zf.read('word/document.xml')
        root = LET.fromstring(doc_xml, parser=xml_parser)
        parts: list[str] = []
        for para in root.iter(_WORD_NS + 'p'):
            chunk = ''.join(
                (node.text or '') if node.tag == _WORD_NS + 't'
                else '\t' if node.tag == _WORD_NS + 'tab'
                else '\n'
                for node in para.iter()
                if node.tag in (_WORD_NS + 't', _WORD_NS + 'tab', _WORD_NS + 'br')
            )
            cleaned = normalize_plain_legacy(chunk)
            if cleaned:
                parts.append(cleaned)
        return '\n'.join(parts)
    if norm_ext == '.pdf':
        import pymupdf

        parts = []
        with pymupdf.open(stream=raw_bytes, filetype='pdf') as doc:
            for page in doc:
                cleaned = normalize_plain_legacy(page.get_text() or '')
                if cleaned:
                    parts.append(cleaned)
        return '\n'.join(parts)
    raise ValueError(f'unsupported_ext:{norm_ext}')


def extract_text_bj27(raw_bytes: bytes, ext: str) -> str:
    """按 beijing_2027_batch（scripts/fetch_beijing_2027.py）原始口径确定性重抽文本。"""
    norm_ext = (ext or '').lower()
    if norm_ext in ('.html', '.htm'):
        html_text = _decode_bytes_bj27(raw_bytes)
        parser = _Bj27VisibleHtmlParser()
        parser.feed(html_text)
        parser.close()
        raw_joined = ''.join(parser.parts)
        lines = [re.sub(r'[ \t\u3000]+', ' ', ln).strip() for ln in raw_joined.splitlines()]
        return '\n'.join(ln for ln in lines if ln)
    if norm_ext == '.docx':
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
        return '\n'.join(blocks)
    if norm_ext == '.pdf':
        import pymupdf

        parts: list[str] = []
        with pymupdf.open(stream=raw_bytes, filetype='pdf') as doc:
            for page in doc:
                txt = (page.get_text() or '').strip()
                if txt:
                    parts.append(txt)
        return '\n'.join(parts)
    if norm_ext in ('.txt', '.md'):
        text = _decode_bytes_bj27(raw_bytes)
        lines = [ln.strip() for ln in text.splitlines()]
        return '\n'.join(ln for ln in lines if ln)
    raise ValueError(f'unsupported_ext:{norm_ext}')


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or '').encode('utf-8')).hexdigest()


def compute_policy_version(
    policy: Any,
    file_shas: list[tuple[str, Optional[str], Optional[str]]],
    clause_count: int,
    clause_digest: str = '',
) -> str:
    """轻量政策版本摘要（绝不扫描全库条款或调大模型）。"""
    payload = '|'.join([
        str(getattr(policy, 'policy_id', '') or ''),
        str(getattr(policy, 'title', '') or ''),
        str(getattr(policy, 'document_no', '') or ''),
        str(getattr(policy, 'status', '') or ''),
        str(getattr(policy, 'published_at', '') or ''),
        str(getattr(policy, 'effective_from', '') or ''),
        str(getattr(policy, 'effective_to', '') or ''),
        str(getattr(policy, 'deadline', '') or ''),
        str(getattr(policy, 'raw_text_sha256', '') or ''),
        str(getattr(policy, 'content_status', '') or ''),
        str(int(clause_count or 0)),
        str(clause_digest or ''),
        ','.join(f'{fid}:{sha or ""}:{esha or ""}' for fid, sha, esha in sorted(file_shas)),
    ])
    return sha256_text(payload)[:16]


def extract_fact_tokens(text: str) -> list[tuple[str, str]]:
    """按蓝本 §2.3 提取文本中的 (kind, token) 事实清单。"""
    found: list[tuple[str, str]] = []
    if not text:
        return found
    for kind, pattern in FACT_TOKENS.items():
        for match in pattern.finditer(text):
            found.append((kind, match.group(0)))
    return found
