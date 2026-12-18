# -*- coding: utf-8 -*-
"""C9.6b · AI 政策发现 Agent 编排引擎（规划 + 三路收集 + 硬验真 + 先查重后抽取）。

硬约束：
1. Step 1 与 Step 4 统一通过 core/llm_gateway.get_llm_client() 传 reasoning_effort='low' 调用，
   并传入登录管理员 actor.tenant_id / actor.uid 记入 module='policy_discovery' 用量账单；
2. 绝不采信模型编造 URL，所有 URL 必须经严格 *.gov.cn 后缀校验 + safe_fetch_url 真实抓取非空正文；
3. DISCOVERY_SEARCH_ENDPOINT 仅从环境变量读取（严禁前端覆盖），不对其自身调用 check_host_dns()，
   对其返回每条 URL 强制严格 *.gov.cn 校验（拒绝 .edu.cn / .org.cn / 商业域名）；
4. Step 3 硬验真后立即查重，仅 dup_status == 'new' 全新条目进入 Step 4，否则跳过 Step 4；
5. 硬上限：max_candidates 默认 5（上限 10）、最多扫描 6 个启用栏目、总预算 50s（超时截断入 alerts）。
"""
from __future__ import annotations

from datetime import datetime
import json
import os
import re
import time
from typing import Any, Callable, Optional
from urllib.parse import quote_plus, urlparse
from uuid import uuid4

import httpx
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from backend.models import (
    AuditLog,
    Policy,
    PolicyDiscoveryCandidate,
    PolicyDiscoveryRun,
    PolicyFile,
    Region,
)
from backend.services.dictionary import ALLOWED_POLICY_TYPES
from backend.services.enterprise import EnterpriseServiceError
from backend.services.llm_usage import attach_llm_usage_hook, record_usage_fallback
from backend.services.policy_discovery import (
    _check_duplicate,
    _get_own_ai_run_ids,
    _notify_admins_new_candidates,
    _save_temp_file,
    _serialize_candidate,
    _serialize_run,
    _utc_now,
    cleanup_stale_discovery_cache,
    clear_ai_pending_candidates,
    load_discovery_channels,
    sync_discovery_channel_sources,
)
from core.llm_gateway import get_llm_client
from core.policy_fetcher import extract_channel_links, fetch_and_extract_policy
from core.privacy_sanitizer import sanitize_chat_messages, sanitize_text
from core.source_guard import (
    SourceGuardError,
    check_host_dns,
    safe_fetch_url,
    validate_source_url,
)

_REGION_KEYWORDS: tuple[tuple[str, str], ...] = (
    ('北京', '110000'),
    ('中关村', '110000'),
    ('京津冀', '110000'),
    ('沈阳', '210100'),
    ('辽宁', '210000'),
    ('国家', '000000'),
    ('全国', '000000'),
    ('工信部', '000000'),
    ('科技部', '000000'),
)
_ISO_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_JSON_FENCE_RE = re.compile(r'```(?:json)?\s*([\s\S]*?)```', re.IGNORECASE)

_DEFAULT_MAX_CANDIDATES = 10
_HARD_MAX_CANDIDATES = 50
_HARD_MAX_CHANNELS = 6
_DEFAULT_BUDGET_SECONDS = 240.0
_PROXY_MAX_BYTES = 2 * 1024 * 1024
_PROXY_TIMEOUT_SECONDS = 30.0
_SEARCH_PROVIDER_DEFAULTS: dict[str, str] = {
    'bocha': 'https://api.bochaai.com/v1/web-search',
    'zhipu': 'https://open.bigmodel.cn/api/paas/v4/web_search',
    'qianfan': 'https://qianfan.baidubce.com/v2/ai_search/web_search',
}
_VALID_SEARCH_PROVIDERS = ('auto', 'searxng', 'bocha', 'zhipu', 'qianfan')
_ZHIPU_QUERY_MAX_CHARS = 70


def _ensure_site_gov_query(search_query: str, *, max_len: Optional[int] = None) -> str:
    """为检索词自动补充 site:gov.cn 限定，并按需满足接口长度上限。"""
    clean = ' '.join((search_query or '').split()).strip()
    if not clean:
        result = 'site:gov.cn'
    elif 'site:' in clean.lower():
        result = clean
    else:
        suffix = ' site:gov.cn'
        if max_len is not None and max_len > len(suffix):
            stem_cap = max_len - len(suffix)
            result = f'{clean[:stem_cap].rstrip()}{suffix}'
        else:
            result = f'{clean}{suffix}'
    if max_len is not None and len(result) > max_len:
        return result[:max_len].rstrip()
    return result


def _resolve_search_provider() -> tuple[Optional[str], str, str]:
    """解析可插拔搜索引擎配置（仅读服务端环境变量，严禁泄露 Key）。"""
    raw_provider = (os.environ.get('DISCOVERY_SEARCH_PROVIDER') or 'auto').strip().lower() or 'auto'
    endpoint = (os.environ.get('DISCOVERY_SEARCH_ENDPOINT') or '').strip()
    api_key = (os.environ.get('DISCOVERY_SEARCH_API_KEY') or '').strip()

    if raw_provider not in _VALID_SEARCH_PROVIDERS:
        return None, '', ''

    if raw_provider in _SEARCH_PROVIDER_DEFAULTS:
        return raw_provider, endpoint or _SEARCH_PROVIDER_DEFAULTS[raw_provider], api_key

    if raw_provider == 'searxng':
        return ('searxng', endpoint, '') if endpoint else (None, '', '')

    # auto：优先已配置商业 Key + 可识别商业端点；否则回落 SearXNG 端点；均无则跳过
    if api_key:
        ep_low = endpoint.lower()
        if 'bocha' in ep_low:
            return 'bocha', endpoint, api_key
        if 'bigmodel' in ep_low or 'zhipu' in ep_low:
            return 'zhipu', endpoint, api_key
        if 'qianfan' in ep_low or 'baidubce' in ep_low:
            return 'qianfan', endpoint, api_key
    if endpoint:
        return 'searxng', endpoint, ''
    return None, '', ''


def validate_strict_gov_url(url: str) -> str:
    """严格 *.gov.cn 官方政务域名白名单校验（拒绝 .edu.cn / .org.cn / 商业站点）。"""
    safe_url = validate_source_url(url)
    host = (urlparse(safe_url).hostname or '').strip().lower()
    if not (host == 'gov.cn' or host.endswith('.gov.cn')):
        raise SourceGuardError(
            422,
            'non_gov_domain_rejected',
            f'AI 政策发现仅允许 *.gov.cn 官方政务域名：{host}',
        )
    return safe_url


def _resolve_llm_client(llm_client: Any = None) -> tuple[Any, Optional[str]]:
    if llm_client is not None:
        return llm_client, 'mock_client'
    try:
        client = get_llm_client()
        models_dict = getattr(client, 'models', None)
        model_name = (
            str(models_dict.get('flash') or models_dict.get('flagship') or '')
            if isinstance(models_dict, dict)
            else None
        )
        return client, model_name
    except RuntimeError as exc:
        msg = str(exc)
        if 'STRICT_INNER_MODEL_ONLY' in msg:
            raise EnterpriseServiceError(503, 'strict_inner_policy_blocked', msg) from exc
        raise EnterpriseServiceError(
            503,
            'llm_not_configured',
            '内网模型服务未配置（缺少 PRIVATE_API_KEY），无法启用 AI 政策发现。',
        ) from exc
    except ValueError as exc:
        raise EnterpriseServiceError(503, 'llm_not_configured', str(exc)) from exc


def _extract_json_dict(raw_text: str) -> dict[str, Any]:
    text = (raw_text or '').strip()
    if not text:
        return {}
    fence = _JSON_FENCE_RE.search(text)
    if fence:
        text = fence.group(1).strip()
    start = text.find('{')
    end = text.rfind('}')
    if start == -1 or end == -1 or end <= start:
        return {}
    try:
        parsed = json.loads(text[start:end + 1])
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _call_llm_json(
    client: Any,
    session: Session,
    *,
    messages: list[dict[str, str]],
    actor: Optional[dict[str, Any]],
    run_id: str,
    model_name: Optional[str],
    model_tier: str = 'flash',
) -> dict[str, Any]:
    sanitized_messages, _ = sanitize_chat_messages(messages)
    tenant_id = (actor or {}).get('tenant_id')
    user_id = (actor or {}).get('uid')
    hook_attached = False
    if tenant_id is not None:
        hook_attached = attach_llm_usage_hook(
            client,
            session,
            tenant_id=int(tenant_id),
            user_id=user_id,
            module='policy_discovery',
            target_id=run_id,
        )

    try:
        llm_resp = client.chat(
            sanitized_messages,
            model_tier=model_tier,
            reasoning_effort='low',
            temperature=0.1,
        )
    except Exception as exc:
        raise EnterpriseServiceError(502, 'llm_call_failed', f'模型调用失败：{type(exc).__name__}') from exc
    finally:
        if hook_attached and callable(getattr(client, 'set_usage_hook', None)):
            try:
                client.set_usage_hook(None)
            except Exception:
                pass

    if not hook_attached and tenant_id is not None:
        record_usage_fallback(
            session,
            llm_resp,
            tenant_id=int(tenant_id),
            user_id=user_id,
            module='policy_discovery',
            target_id=run_id,
            model_name=model_name,
            call_type='chat',
        )

    raw_content = getattr(llm_resp, 'content', None)
    if raw_content is None:
        if isinstance(llm_resp, dict):
            raw_content = llm_resp.get('content', '')
        elif isinstance(llm_resp, str):
            raw_content = llm_resp
        else:
            raw_content = ''
    return _extract_json_dict(str(raw_content or ''))


def _region_stem(name: str) -> str:
    s = (name or '').strip()
    for suf in ('特别行政区', '维吾尔自治区', '壮族自治区', '回族自治区', '自治区', '地区', '省', '市', '盟'):
        if s.endswith(suf) and len(s) - len(suf) >= 2:
            return s[:-len(suf)]
    return s


def _resolve_region_token(
    raw_token: str,
    region_rows: list[Region],
    region_map: dict[str, str],
) -> tuple[str, str, Optional[str]]:
    """解析标准 6 位编码、省市名/别名或自定义区县/园区词。

    返回 (standard_code, display_token, custom_query_term_or_none)。
    """
    tok = str(raw_token or '').strip()
    if not tok:
        return '000000', '', None
    if tok in region_map:
        return tok, tok, None

    for r in region_rows:
        r_name = (r.region_name or '').strip()
        r_stem = _region_stem(r_name)
        alias_list = [a.strip() for a in re.split(r'[,，;；\s]+', r.aliases or '') if a.strip()]
        if tok == r_name or (len(r_stem) >= 2 and tok == r_stem) or tok in alias_list:
            return r.region_code, r.region_code, None

    best_code = '000000'
    best_score = (0, 0)
    for r in region_rows:
        if r.region_code == '000000':
            continue
        r_name = (r.region_name or '').strip()
        r_stem = _region_stem(r_name)
        lvl_rank = 2 if (r.level or '') == 'municipal' else 1
        candidates = [c for c in (r_name, r_stem) if len(c) >= 2]
        for a in re.split(r'[,，;；\s]+', r.aliases or ''):
            a_clean = a.strip()
            if len(a_clean) >= 2:
                candidates.append(a_clean)
        for cand_name in candidates:
            if cand_name in tok:
                sc = (lvl_rank, len(cand_name))
                if sc > best_score:
                    best_score = sc
                    best_code = r.region_code
    return best_code, tok, tok


def _normalize_plan(
    raw_plan: dict[str, Any],
    clean_query: str,
    requested_regions: Optional[list[str]],
    region_rows: Optional[list[Region]] = None,
    region_map: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    rows = list(region_rows or [])
    rmap = dict(region_map or {r.region_code: r.region_name for r in rows})
    if not rmap:
        rmap = {'000000': '全国', '110000': '北京市', '210000': '辽宁省', '210100': '沈阳市'}

    target_codes: list[str] = []
    display_regions: list[str] = []
    inject_terms: list[str] = []

    def _add_token(tok: str) -> None:
        code, disp, custom_term = _resolve_region_token(tok, rows, rmap)
        if not disp:
            return
        if code not in target_codes:
            target_codes.append(code)
        if disp not in display_regions:
            display_regions.append(disp)
        if custom_term:
            if custom_term not in inject_terms:
                inject_terms.append(custom_term)
        elif code != '000000':
            r_name = rmap.get(code)
            if r_name and r_name not in inject_terms:
                inject_terms.append(r_name)

    req_list = [str(r).strip() for r in (requested_regions or []) if str(r).strip()]
    if req_list:
        for tok in req_list:
            _add_token(tok)
    else:
        for r_tok in (raw_plan.get('region_codes') or []):
            s_tok = str(r_tok).strip()
            if not s_tok:
                continue
            code, disp, custom_term = _resolve_region_token(s_tok, rows, rmap)
            if code in rmap and (s_tok == code or custom_term is None):
                if code not in target_codes:
                    target_codes.append(code)
                if disp not in display_regions:
                    display_regions.append(disp)
                if code != '000000' and rmap.get(code) and rmap[code] not in inject_terms:
                    inject_terms.append(rmap[code])
        if not target_codes:
            inferred_codes: list[str] = []
            for r in rows:
                if r.region_code == '000000':
                    continue
                r_stem = _region_stem(r.region_name)
                if r.region_name in clean_query or (len(r_stem) >= 2 and r_stem in clean_query):
                    if r.region_code not in inferred_codes:
                        inferred_codes.append(r.region_code)
            for kw, code in _REGION_KEYWORDS:
                if kw in clean_query and code in rmap and code not in inferred_codes:
                    inferred_codes.append(code)
            if inferred_codes:
                for c in inferred_codes[:4]:
                    _add_token(c)
            else:
                target_codes = ['000000']
                display_regions = ['000000']

    raw_kws = raw_plan.get('keywords') or []
    keywords: list[str] = []
    if isinstance(raw_kws, list):
        for kw in raw_kws:
            s = str(kw or '').strip()
            if len(s) >= 2 and s not in keywords:
                keywords.append(s[:32])
    if not keywords:
        tokens = [t.strip() for t in re.split(r'[\s,，、;；]+', clean_query) if len(t.strip()) >= 2]
        keywords = tokens[:6] or [clean_query[:24]]

    raw_pts = raw_plan.get('policy_types') or []
    policy_types: list[str] = []
    if isinstance(raw_pts, list):
        for pt in raw_pts:
            s = str(pt or '').strip()
            if s in ALLOWED_POLICY_TYPES and s not in policy_types:
                policy_types.append(s)

    raw_queries = raw_plan.get('search_queries') or []
    search_queries: list[str] = []
    if isinstance(raw_queries, list):
        for sq in raw_queries:
            s = str(sq or '').strip()
            if len(s) >= 2 and s not in search_queries:
                search_queries.append(s[:80])
    if not search_queries:
        search_queries = [clean_query[:80]]

    if req_list and inject_terms:
        enriched_queries: list[str] = []
        for sq in search_queries[:3]:
            missing_terms = [
                t for t in inject_terms[:2]
                if t not in sq and _region_stem(t) not in sq
            ]
            if missing_terms:
                enriched_queries.append(f'{" ".join(missing_terms)} {sq}'.strip()[:80])
            else:
                enriched_queries.append(sq)
        search_queries = enriched_queries

    return {
        'region_codes': display_regions[:6],
        'target_region_codes': target_codes[:6],
        'custom_region_terms': [t for t in inject_terms if t not in rmap.values()][:6],
        'keywords': keywords[:8],
        'policy_types': policy_types[:4],
        'search_queries': search_queries[:3],
    }


def _match_score(text: str, keywords: list[str]) -> int:
    if not text or not keywords:
        return 0
    low = text.lower()
    return sum(1 for kw in keywords if kw.lower() in low)


def run_site_search_tool(
    channel: dict[str, Any],
    search_query: str,
    *,
    resolver: Optional[Callable[[str], list[str]]] = None,
    http_client_factory: Optional[Callable[..., Any]] = None,
    timeout: float = _PROXY_TIMEOUT_SECONDS,
) -> tuple[list[dict[str, str]], Optional[str]]:
    """工具 B：解析 {query}（quote_plus 编码）官方站内搜索模板，兼容 HTML 与 JSON 返回。"""
    tmpl = str(channel.get('site_search_url') or '').strip()
    if not tmpl:
        return [], None

    encoded_q = quote_plus(search_query.strip())
    if '{query}' in tmpl:
        target_url = tmpl.replace('{query}', encoded_q)
    else:
        sep = '&' if '?' in tmpl else '?'
        target_url = f'{tmpl}{sep}q={encoded_q}'

    try:
        validate_strict_gov_url(target_url)
    except SourceGuardError as exc:
        return [], exc.message

    res = safe_fetch_url(
        target_url,
        timeout=timeout,
        max_bytes=_PROXY_MAX_BYTES,
        resolver=resolver,
        http_client_factory=http_client_factory,
    )
    if not res['ok']:
        return [], res['error']

    raw_bytes: bytes = res['raw_bytes']
    ct = str(res.get('content_type') or '').lower()
    items: list[dict[str, str]] = []
    seen: set[str] = set()

    stripped = raw_bytes.lstrip()
    if 'json' in ct or stripped.startswith((b'{', b'[')):
        try:
            payload = json.loads(raw_bytes.decode('utf-8', errors='replace'))
            rows = []
            if isinstance(payload, list):
                rows = payload
            elif isinstance(payload, dict):
                for key in ('results', 'items', 'data', 'records', 'list'):
                    val = payload.get(key)
                    if isinstance(val, list):
                        rows = val
                        break
            for row in rows:
                if not isinstance(row, dict):
                    continue
                u = str(row.get('url') or row.get('link') or row.get('href') or '').strip()
                t = str(row.get('title') or row.get('name') or '').strip()
                if not u:
                    continue
                try:
                    safe_u = validate_strict_gov_url(u)
                except SourceGuardError:
                    continue
                if safe_u not in seen:
                    seen.add(safe_u)
                    items.append({'url': safe_u, 'anchor_text': t[:256]})
            return items, None
        except Exception:
            pass

    links = extract_channel_links(
        raw_bytes,
        res['final_url'],
        link_pattern=channel.get('link_pattern'),
        limit=15,
    )
    for lk in links:
        try:
            safe_u = validate_strict_gov_url(lk['url'])
        except SourceGuardError:
            continue
        if safe_u not in seen:
            seen.add(safe_u)
            items.append({'url': safe_u, 'anchor_text': (lk.get('anchor_text') or '')[:256]})
    return items, None


def _read_proxy_bytes(
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    params: Optional[dict[str, Any]] = None,
    json_body: Optional[dict[str, Any]] = None,
    fallback_url: Optional[str] = None,
    http_client_factory: Optional[Callable[..., Any]] = None,
) -> tuple[Optional[bytes], Optional[str]]:
    client_factory = http_client_factory or httpx.Client
    try:
        with client_factory(
            trust_env=False,
            follow_redirects=False,
            timeout=_PROXY_TIMEOUT_SECONDS,
            headers=headers,
        ) as client:
            stream_fn = getattr(client, 'stream', None)
            if callable(stream_fn):
                req_kw: dict[str, Any] = {}
                if params is not None:
                    req_kw['params'] = params
                if json_body is not None:
                    req_kw['json'] = json_body
                with stream_fn(method, url, **req_kw) as resp:
                    code = int(getattr(resp, 'status_code', 0) or 0)
                    if not (200 <= code < 300):
                        return None, f'搜索扩展口返回 HTTP {code}'
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes():
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > _PROXY_MAX_BYTES:
                            return None, '搜索扩展口返回体超过 2 MB 上限'
                        chunks.append(chunk)
                    return b''.join(chunks), None

            if method == 'POST':
                post_fn = getattr(client, 'post', None)
                if callable(post_fn):
                    try:
                        resp = post_fn(url, json=json_body)
                    except TypeError:
                        resp = post_fn(url)
                else:
                    resp = client.get(url)
            else:
                try:
                    resp = client.get(url, params=params) if params is not None else client.get(url)
                except TypeError:
                    resp = client.get(fallback_url or url)

            code = int(getattr(resp, 'status_code', 0) or 0)
            if not (200 <= code < 300):
                return None, f'搜索扩展口返回 HTTP {code}'
            raw_bytes = bytes(getattr(resp, 'content', b'') or b'')
            if len(raw_bytes) > _PROXY_MAX_BYTES:
                return None, '搜索扩展口返回体超过 2 MB 上限'
            return raw_bytes, None
    except Exception as exc:
        return None, f'搜索扩展口请求失败：{type(exc).__name__}'


def _extract_provider_rows(provider: str, data: Any) -> list[tuple[str, str]]:
    if not isinstance(data, dict):
        return []
    pairs: list[tuple[str, str]] = []
    if provider == 'bocha':
        rows = (((data.get('data') or {}).get('webPages') or {}).get('value') or [])
        if isinstance(rows, list):
            for r in rows:
                if isinstance(r, dict):
                    pairs.append((str(r.get('url') or '').strip(), str(r.get('name') or r.get('title') or '').strip()))
    elif provider == 'zhipu':
        rows = data.get('search_result') or []
        if isinstance(rows, list):
            for r in rows:
                if isinstance(r, dict):
                    pairs.append((str(r.get('link') or r.get('url') or '').strip(), str(r.get('title') or '').strip()))
    elif provider == 'qianfan':
        rows = data.get('references') or []
        if isinstance(rows, list):
            for r in rows:
                if isinstance(r, dict):
                    pairs.append((str(r.get('url') or '').strip(), str(r.get('title') or '').strip()))
    else:
        rows = data.get('results') or []
        if isinstance(rows, list):
            for r in rows:
                if isinstance(r, dict):
                    pairs.append((str(r.get('url') or '').strip(), str(r.get('title') or '').strip()))
    return pairs


def fetch_search_proxy_results(
    search_query: str,
    *,
    limit: int = 10,
    http_client_factory: Optional[Callable[..., Any]] = None,
) -> tuple[list[dict[str, str]], Optional[str]]:
    """工具 C：可插拔搜索引擎适配器（auto/searxng/bocha/zhipu/qianfan），结果强验 *.gov.cn。"""
    provider, endpoint, api_key = _resolve_search_provider()
    if provider is None:
        return [], None

    if provider in _SEARCH_PROVIDER_DEFAULTS and not api_key:
        return [], '商业搜索服务未配置 API 密钥（DISCOVERY_SEARCH_API_KEY）'

    parsed = urlparse(endpoint)
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
        return [], 'DISCOVERY_SEARCH_ENDPOINT 格式不合法'

    eff_limit = max(1, min(50, int(limit or 10)))
    if provider == 'searxng':
        q_str = _ensure_site_gov_query(search_query)
        if '{query}' in endpoint:
            req_url = endpoint.replace('{query}', quote_plus(q_str))
            params = None
            fallback_url = req_url
        else:
            req_url = endpoint
            params = {'q': q_str, 'format': 'json'}
            fallback_url = f'{req_url}{"&" if "?" in req_url else "?"}q={quote_plus(q_str)}&format=json'
        raw_bytes, req_err = _read_proxy_bytes(
            method='GET',
            url=req_url,
            headers={'Accept': 'application/json'},
            params=params,
            fallback_url=fallback_url,
            http_client_factory=http_client_factory,
        )
    elif provider == 'bocha':
        q_str = _ensure_site_gov_query(search_query)
        raw_bytes, req_err = _read_proxy_bytes(
            method='POST',
            url=endpoint,
            headers={
                'Accept': 'application/json',
                'Content-Type': 'application/json',
                'Authorization': f'Bearer {api_key}',
            },
            json_body={
                'query': q_str,
                'count': eff_limit,
                'freshness': 'noLimit',
                'summary': False,
            },
            http_client_factory=http_client_factory,
        )
    elif provider == 'zhipu':
        q_str = _ensure_site_gov_query(search_query, max_len=_ZHIPU_QUERY_MAX_CHARS)
        raw_bytes, req_err = _read_proxy_bytes(
            method='POST',
            url=endpoint,
            headers={
                'Accept': 'application/json',
                'Content-Type': 'application/json',
                'Authorization': f'Bearer {api_key}',
            },
            json_body={
                'search_query': q_str,
                'search_engine': 'search_std',
                'count': eff_limit,
            },
            http_client_factory=http_client_factory,
        )
    else:  # qianfan
        q_str = _ensure_site_gov_query(search_query)
        raw_bytes, req_err = _read_proxy_bytes(
            method='POST',
            url=endpoint,
            headers={
                'Accept': 'application/json',
                'Content-Type': 'application/json',
                'Authorization': f'Bearer {api_key}',
            },
            json_body={
                'messages': [{'role': 'user', 'content': q_str}],
                'resource_type_filter': [{'type': 'web', 'top_k': eff_limit}],
            },
            http_client_factory=http_client_factory,
        )

    if req_err is not None or raw_bytes is None:
        return [], req_err or '搜索扩展口请求失败'

    try:
        data = json.loads(raw_bytes.decode('utf-8', errors='replace'))
    except Exception:
        return [], '搜索扩展口返回非合法 JSON'

    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for cand_url, cand_title in _extract_provider_rows(provider, data):
        if not cand_url:
            continue
        try:
            safe_url = validate_strict_gov_url(cand_url)
        except SourceGuardError:
            continue
        if safe_url not in seen:
            seen.add(safe_url)
            out.append({'url': safe_url, 'anchor_text': cand_title[:256]})
        if len(out) >= max(1, int(limit)):
            break
    return out, None


def _build_skip_urls(
    session: Session,
    *,
    owner_sub: Optional[str] = None,
    include_own_ai_pending: bool = False,
) -> set[str]:
    skip: set[str] = set()
    clauses = [
        PolicyDiscoveryCandidate.status.in_(('ignored', 'rejected')),
        and_(
            PolicyDiscoveryCandidate.status == 'pending',
            PolicyDiscoveryCandidate.discovery_mode != 'ai_discovery',
        ),
        PolicyDiscoveryCandidate.verification_status.in_(
            ('anti_bot', 'ssrf_blocked', 'fake_ip', 'unsupported_mime')
        ),
    ]
    if include_own_ai_pending and owner_sub:
        own_run_ids = _get_own_ai_run_ids(session, owner_sub)
        if own_run_ids:
            clauses.append(
                and_(
                    PolicyDiscoveryCandidate.status == 'pending',
                    PolicyDiscoveryCandidate.discovery_mode == 'ai_discovery',
                    PolicyDiscoveryCandidate.run_id.in_(own_run_ids),
                )
            )
    for s_url, f_url in (
        session.query(PolicyDiscoveryCandidate.source_url, PolicyDiscoveryCandidate.final_url)
        .filter(or_(*clauses))
        .all()
    ):
        if s_url and str(s_url).strip():
            skip.add(str(s_url).strip())
        if f_url and str(f_url).strip():
            skip.add(str(f_url).strip())
    for r in session.query(Policy.source_url).filter(Policy.source_url.is_not(None)).all():
        if r[0] and str(r[0]).strip():
            skip.add(str(r[0]).strip())
    for r in session.query(PolicyFile.source_url).filter(PolicyFile.source_url.is_not(None)).all():
        if r[0] and str(r[0]).strip():
            skip.add(str(r[0]).strip())
    return skip


def _build_pending_shas(
    session: Session,
    *,
    owner_sub: Optional[str] = None,
    include_own_ai_pending: bool = False,
) -> set[str]:
    clauses = [
        PolicyDiscoveryCandidate.discovery_mode != 'ai_discovery',
    ]
    if include_own_ai_pending and owner_sub:
        own_run_ids = _get_own_ai_run_ids(session, owner_sub)
        if own_run_ids:
            clauses.append(
                and_(
                    PolicyDiscoveryCandidate.discovery_mode == 'ai_discovery',
                    PolicyDiscoveryCandidate.run_id.in_(own_run_ids),
                )
            )
    return {
        str(r[0]).strip()
        for r in session.query(PolicyDiscoveryCandidate.file_sha256)
        .filter(
            PolicyDiscoveryCandidate.status == 'pending',
            PolicyDiscoveryCandidate.file_sha256.is_not(None),
            or_(*clauses),
        )
        .all()
        if r[0]
    }


def run_ai_policy_discovery(
    session: Session,
    *,
    query: str,
    region_codes: Optional[list[str]] = None,
    max_candidates: int = _DEFAULT_MAX_CANDIDATES,
    clear_previous_pending: bool = True,
    actor: Optional[dict[str, Any]] = None,
    llm_client: Any = None,
    resolver: Optional[Callable[[str], list[str]]] = None,
    http_client_factory: Optional[Callable[..., Any]] = None,
    proxy_http_client_factory: Optional[Callable[..., Any]] = None,
    budget_seconds: float = _DEFAULT_BUDGET_SECONDS,
    time_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """执行 AI 政策发现 Agent 四步闭环（规划 -> 收集 -> 验真查重 -> 按需 LLM 抽取）。"""
    clean_query, _ = sanitize_text((query or '').strip())
    if len(clean_query) < 2:
        raise EnterpriseServiceError(422, 'invalid_query', '请输入至少 2 个字的政策检索需求')

    client, model_name = _resolve_llm_client(llm_client)
    eff_max = max(1, min(_HARD_MAX_CANDIDATES, int(max_candidates or _DEFAULT_MAX_CANDIDATES)))
    eff_budget = max(0.05, float(budget_seconds or _DEFAULT_BUDGET_SECONDS))
    t_start = time_fn()
    actor_sub = str((actor or {}).get('sub') or '').strip() or 'admin'

    cleanup_stale_discovery_cache(session)
    all_channels = load_discovery_channels()
    sync_discovery_channel_sources(session, channels=all_channels)
    region_rows = session.query(Region).order_by(Region.region_code.asc()).all()
    region_map = {r.region_code: r.region_name for r in region_rows}

    now = _utc_now()
    run_id = f'DRUN-AI-{now.strftime("%Y%m%d%H%M%S")}-{uuid4().hex[:6].upper()}'
    run = PolicyDiscoveryRun(
        run_id=run_id,
        run_type='ai_discovery',
        query_text=clean_query[:250],
        status='running',
        triggered_by=actor_sub,
        started_at=now,
    )
    session.add(run)
    # 提前释放写锁，避免 SQLite 下后续 Step 1 / Step 4 独立短会话写入 LlmUsageLog 时锁冲突
    session.commit()

    # Step 1: 自然语言检索规划
    plan_messages = [
        {
            'role': 'system',
            'content': (
                '你是企业政策发现规划助手。请把用户需求拆解为严格 JSON：'
                '{"region_codes":["标准GB/T 2260六位行政区划代码，全国用000000"],'
                '"keywords":["关键词1","关键词2"],'
                '"policy_types":["资质认定"|"财政补贴"|"税收优惠"|"研发创新"|"人才支持"|"合规义务"|"融资支持"|"产业扶持"],'
                '"search_queries":["精简检索词"]}。仅输出 JSON 对象，禁止编造具体网址。'
            ),
        },
        {'role': 'user', 'content': clean_query},
    ]
    try:
        raw_plan = _call_llm_json(
            client,
            session,
            messages=plan_messages,
            actor=actor,
            run_id=run_id,
            model_name=model_name,
            model_tier='flash',
        )
    except EnterpriseServiceError as exc:
        run.status = 'failed'
        run.error_count = 1
        run.alerts_json = [{'status': exc.code, 'error': exc.message}]
        run.finished_at = _utc_now()
        session.commit()
        raise

    # Step 1 规划成功后，再按发起管理员归属清空上次 AI 临时候选并立即提交（释放 SQLite 写锁 + 触发物理删缓存）
    if clear_previous_pending:
        clear_ai_pending_candidates(session, owner_sub=actor_sub)
        session.commit()

    plan = _normalize_plan(raw_plan, clean_query, region_codes, region_rows=region_rows, region_map=region_map)
    target_region_codes = plan.pop('target_region_codes', ['000000'])
    plan.pop('custom_region_terms', None)
    used_tools: list[str] = []
    alerts: list[dict[str, Any]] = []
    truncated = False

    # Step 2: 三路确定性工具收集候选 URL
    enabled_channels = [ch for ch in all_channels if ch.get('enabled', True)]
    target_code_set = set(target_region_codes)
    local_channels = [
        ch for ch in enabled_channels
        if ch.get('region_code') in target_code_set and ch.get('region_code') != '000000'
    ]
    national_channels = [ch for ch in enabled_channels if ch.get('region_code') == '000000']
    if local_channels:
        selected_channels = [ch for ch in enabled_channels if ch.get('region_code') in target_code_set]
    elif target_code_set and target_code_set != {'000000'}:
        selected_channels = national_channels
    else:
        selected_channels = national_channels or enabled_channels
    selected_channels = selected_channels[:_HARD_MAX_CHANNELS]

    collected: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    def _add_candidate_link(item: dict[str, Any]) -> None:
        raw_u = str(item.get('url') or '').strip()
        if not raw_u:
            return
        try:
            safe_u = validate_strict_gov_url(raw_u)
        except SourceGuardError as exc:
            alerts.append({'url': raw_u, 'status': 'non_gov_domain_rejected', 'error': exc.message})
            return
        if safe_u not in seen_urls:
            seen_urls.add(safe_u)
            item_copy = dict(item)
            item_copy['url'] = safe_u
            collected.append(item_copy)

    # 工具 A：白名单栏目精准巡检（最多 6 个）
    if selected_channels:
        used_tools.append('channel_filter')
    for ch in selected_channels:
        if (time_fn() - t_start) >= eff_budget:
            truncated = True
            alerts.append({'channel_id': ch['channel_id'], 'status': 'budget_exceeded', 'error': f'达到总时间预算（{int(eff_budget)}s），已截断剩余栏目扫描'})
            break
        list_res = safe_fetch_url(
            ch['list_url'],
            resolver=resolver,
            http_client_factory=http_client_factory,
        )
        if not list_res['ok']:
            alerts.append({
                'channel_id': ch['channel_id'],
                'url': ch['list_url'],
                'status': list_res['status'],
                'error': list_res['error'],
            })
            continue
        links = extract_channel_links(
            list_res['raw_bytes'],
            list_res['final_url'],
            link_pattern=ch.get('link_pattern'),
            limit=20,
        )
        scored: list[tuple[int, dict[str, str]]] = []
        for lk in links:
            sc = _match_score(lk.get('anchor_text') or '', plan['keywords'])
            scored.append((sc, lk))
        scored.sort(key=lambda x: x[0], reverse=True)
        picked = [lk for sc, lk in scored if sc > 0]
        for lk in picked:
            _add_candidate_link({
                'url': lk['url'],
                'anchor_text': lk.get('anchor_text') or '',
                'channel_id': ch['channel_id'],
                'source_id': ch['source_id'],
                'region_code': ch['region_code'],
                'region_name': ch['region_name'],
                'policy_type': ch['default_policy_type'],
            })

    # 工具 B：{query} 站内搜索模板（若栏目配了 site_search_url）
    for ch in selected_channels:
        if not ch.get('site_search_url'):
            continue
        if 'site_search' not in used_tools:
            used_tools.append('site_search')
        if (time_fn() - t_start) >= eff_budget:
            truncated = True
            break
        for sq in plan['search_queries'][:1]:
            b_links, b_err = run_site_search_tool(
                ch,
                sq,
                resolver=resolver,
                http_client_factory=http_client_factory,
            )
            if b_err:
                alerts.append({'channel_id': ch['channel_id'], 'status': 'site_search_error', 'error': b_err})
            for lk in b_links:
                _add_candidate_link({
                    'url': lk['url'],
                    'anchor_text': lk.get('anchor_text') or '',
                    'channel_id': ch['channel_id'],
                    'source_id': ch['source_id'],
                    'region_code': ch['region_code'],
                    'region_name': ch['region_name'],
                    'policy_type': ch['default_policy_type'],
                })

    # 工具 C：可插拔搜索引擎扩展口（SearXNG / Bocha / Zhipu / Qianfan）
    proxy_provider, _, _ = _resolve_search_provider()
    if proxy_provider is not None:
        used_tools.append('search_proxy')
        for sq in plan['search_queries'][:2]:
            if (time_fn() - t_start) >= eff_budget:
                truncated = True
                break
            c_links, c_err = fetch_search_proxy_results(
                sq,
                limit=eff_max * 2,
                http_client_factory=proxy_http_client_factory or http_client_factory,
            )
            if c_err:
                alerts.append({'status': 'search_proxy_error', 'error': c_err})
            for lk in c_links:
                _add_candidate_link({
                    'url': lk['url'],
                    'anchor_text': lk.get('anchor_text') or '',
                    'channel_id': None,
                    'source_id': None,
                    'region_code': target_region_codes[0] if target_region_codes else '000000',
                    'region_name': None,
                    'policy_type': plan['policy_types'][0] if plan['policy_types'] else '产业扶持',
                })

    # Step 3: 硬上限控制 + 硬验真抓正文 + 立即查重（仅 new 有效条目进 Step 4）
    skip_urls = _build_skip_urls(
        session,
        owner_sub=actor_sub,
        include_own_ai_pending=(not clear_previous_pending),
    )
    pending_shas = _build_pending_shas(
        session,
        owner_sub=actor_sub,
        include_own_ai_pending=(not clear_previous_pending),
    )

    fetched_count = 0
    dup_cnt = 0
    err_cnt = 0
    verified_new_items: list[dict[str, Any]] = []

    for item in collected:
        if len(verified_new_items) >= eff_max:
            break
        if (time_fn() - t_start) >= eff_budget:
            truncated = True
            alerts.append({'status': 'budget_exceeded', 'error': f'达到发现总时间预算（{int(eff_budget)}s），已截断剩余链接抓捕'})
            break
        detail_url = item['url']
        if detail_url in skip_urls:
            dup_cnt += 1
            continue

        fetched_count += 1
        res = fetch_and_extract_policy(
            detail_url,
            anchor_text=item.get('anchor_text') or '',
            default_region_code=item.get('region_code'),
            default_region_name=item.get('region_name'),
            default_policy_type=item.get('policy_type'),
            resolver=resolver,
            http_client_factory=http_client_factory,
        )
        if not res['ok']:
            err_cnt += 1
            alerts.append({
                'url': detail_url,
                'status': res['verification_status'],
                'error': res['verification_error'],
            })
            continue

        file_sha = res['file_sha256']
        text_sha = res['text_sha256']
        if file_sha and file_sha in pending_shas:
            dup_cnt += 1
            continue

        dup_status, _dup_pid = _check_duplicate(
            session,
            source_url=detail_url,
            final_url=res['final_url'],
            file_sha256=file_sha,
            text_sha256=text_sha,
        )
        if dup_status != 'new':
            dup_cnt += 1
            continue

        skip_urls.add(detail_url)
        if res.get('final_url'):
            skip_urls.add(str(res['final_url']))
        if file_sha:
            pending_shas.add(file_sha)
        verified_new_items.append({'item': item, 'fetch': res})

    # Step 4: 仅针对全新有效条目调用 LLM 抽取元数据（无全新条目则彻底跳过）
    skipped_llm_extract = len(verified_new_items) == 0
    prepared_candidates: list[dict[str, Any]] = []
    region_map = {r.region_code: r.region_name for r in session.query(Region).all()}

    for entry in verified_new_items:
        item = entry['item']
        res = entry['fetch']
        meta = dict(res['metadata'] or {})

        if (time_fn() - t_start) < eff_budget:
            excerpt, _ = sanitize_text((res['extracted_text'] or '')[:3000])
            extract_messages = [
                {
                    'role': 'system',
                    'content': (
                        '你是政策结构化抽取助手。请仅依据下面已验证的官方政策原文前段提取严格 JSON：'
                        '{"title":"政策标题","issuer":"发文机关或null","document_no":"发文字号或null",'
                        '"region_code":"标准GB/T 2260六位行政区划代码，全国用000000","policy_type":"标准类型",'
                        '"published_at":"YYYY-MM-DD或null","deadline":"YYYY-MM-DD或null"}。'
                        '不得编造原文不存在的信息。'
                    ),
                },
                {'role': 'user', 'content': excerpt},
            ]
            try:
                llm_meta = _call_llm_json(
                    client,
                    session,
                    messages=extract_messages,
                    actor=actor,
                    run_id=run_id,
                    model_name=model_name,
                    model_tier='flash',
                )
            except EnterpriseServiceError as exc:
                llm_meta = {}
                alerts.append({'url': item['url'], 'status': exc.code, 'error': exc.message})
        else:
            truncated = True
            llm_meta = {}
            alerts.append({'url': item['url'], 'status': 'budget_exceeded', 'error': '达到总时间预算，元数据采用确定性规则兜底'})

        # 确定性核验 LLM 抽取字段，非法值回退规则提取
        llm_title = str(llm_meta.get('title') or '').strip()
        final_title = (llm_title if len(llm_title) >= 4 else (meta.get('title') or item.get('anchor_text') or '未命名官方政策'))[:500]
        llm_issuer = str(llm_meta.get('issuer') or '').strip() or None
        final_issuer = (llm_issuer or meta.get('issuer') or None)
        if final_issuer:
            final_issuer = final_issuer[:250]
        llm_doc = str(llm_meta.get('document_no') or '').strip() or None
        final_doc = (llm_doc or meta.get('document_no') or None)
        if final_doc:
            final_doc = final_doc[:120]

        llm_rc = str(llm_meta.get('region_code') or '').strip()
        fallback_rc = str(meta.get('region_code') or item.get('region_code') or '000000').strip()
        final_rc = llm_rc if llm_rc in region_map else fallback_rc
        if final_rc not in region_map:
            final_rc = '000000'
        final_rname = region_map.get(final_rc) or meta.get('region_name') or item.get('region_name')

        llm_pt = str(llm_meta.get('policy_type') or '').strip()
        fallback_pt = str(meta.get('policy_type') or item.get('policy_type') or '产业扶持').strip()
        final_pt = llm_pt if llm_pt in ALLOWED_POLICY_TYPES else (
            fallback_pt if fallback_pt in ALLOWED_POLICY_TYPES else '产业扶持'
        )

        llm_pub = str(llm_meta.get('published_at') or '').strip()
        final_pub = llm_pub if _ISO_DATE_RE.match(llm_pub) else meta.get('published_at')
        llm_ddl = str(llm_meta.get('deadline') or '').strip()
        final_ddl = llm_ddl if _ISO_DATE_RE.match(llm_ddl) else meta.get('deadline')

        prepared_candidates.append({
            'item': item,
            'res': res,
            'title': final_title,
            'issuer': final_issuer,
            'document_no': final_doc,
            'region_code': final_rc,
            'region_name': final_rname,
            'policy_type': final_pt,
            'published_at': final_pub,
            'deadline': final_ddl,
        })

    created_candidates: list[dict[str, Any]] = []
    for prep in prepared_candidates:
        item = prep['item']
        res = prep['res']
        cid = f'DCAND-{uuid4().hex[:12].upper()}'
        temp_key = _save_temp_file(cid, res['raw_ext'], res['raw_bytes'])
        cand_now = _utc_now()
        cand = PolicyDiscoveryCandidate(
            candidate_id=cid,
            run_id=run_id,
            discovery_mode='ai_discovery',
            channel_id=item.get('channel_id'),
            source_id=item.get('source_id'),
            source_url=item['url'],
            final_url=res['final_url'],
            verification_status='verified',
            dup_status='new',
            raw_ext=res['raw_ext'],
            file_sha256=res['file_sha256'],
            text_sha256=res['text_sha256'],
            storage_temp_key=temp_key,
            extracted_preview=res['extracted_preview'],
            title=prep['title'],
            issuer=prep['issuer'],
            document_no=prep['document_no'],
            region_code=prep['region_code'],
            region_name=prep['region_name'],
            policy_type=prep['policy_type'],
            published_at=prep['published_at'],
            deadline=prep['deadline'],
            status='pending',
            created_at=cand_now,
            updated_at=cand_now,
        )
        session.add(cand)
        created_candidates.append(_serialize_candidate(cand))

    new_cnt = len(created_candidates)
    run.fetched_count = fetched_count
    run.new_candidates_count = new_cnt
    run.duplicate_count = dup_cnt
    run.error_count = err_cnt
    run.alerts_json = alerts
    if err_cnt == 0 and not truncated:
        run.status = 'completed'
    elif new_cnt > 0 or dup_cnt > 0 or not alerts:
        run.status = 'partial_failed' if err_cnt > 0 else 'completed'
    else:
        run.status = 'failed'
    run.finished_at = _utc_now()

    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'admin'),
        role=str((actor or {}).get('role') or 'admin'),
        tenant_id=(actor or {}).get('tenant_id'),
        action='policy_discovery_ai_search',
        target=f'discovery_run:{run_id}',
        detail=json.dumps({
            'used_tools': used_tools,
            'fetched': fetched_count,
            'new_candidates': new_cnt,
            'duplicates': dup_cnt,
            'errors': err_cnt,
            'truncated': truncated,
            'skipped_llm_extract': skipped_llm_extract,
        }, ensure_ascii=False),
        created_at=run.finished_at,
    ))
    session.flush()
    _notify_admins_new_candidates(session, count=new_cnt, run_id=run_id)

    return {
        'run': _serialize_run(run),
        'plan': {
            **plan,
            'used_tools': used_tools,
        },
        'candidates': created_candidates,
        'truncated': truncated,
        'skipped_llm_extract': skipped_llm_extract,
    }
