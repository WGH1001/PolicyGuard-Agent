# -*- coding: utf-8 -*-
"""C9.6a · 重点地区官方栏目巡检、单篇 URL 直抓预览、候选池治理与缓存清理服务。

铁律：
1. 只抓取 config/discovery_channels.yaml 登记的 *.gov.cn 官方渠道与合法官方 URL；
2. 巡检与 URL 直抓先过 safe_fetch_url + 抽取验真 + SHA256 查重，统一入候选池；
3. 入库复用 policy.import_manual_policy(..., allow_verified_pdf=True)，绝不绕过切条与 SHA 校验；
4. 仅 pending 且 verified+new 的候选保留 discovery_cache 临时原文，处理后即时物理删除；
5. 本模块严禁向标准输出打印调试信息。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse
from uuid import uuid4

from sqlalchemy import and_, event, or_
from sqlalchemy.orm import Session
import yaml

from backend.models import (
    AuditLog,
    Policy,
    PolicyDiscoveryCandidate,
    PolicyDiscoveryRun,
    PolicyFile,
    PolicySource,
    Region,
    User,
)
from backend.services.dictionary import ALLOWED_POLICY_TYPES
from backend.services.enterprise import EnterpriseServiceError
from backend.services.notifications import create_notification_safe
from backend.services.policy import _storage_root, import_manual_policy
from core.policy_fetcher import extract_channel_links, fetch_and_extract_policy
from core.source_guard import SourceGuardError, safe_fetch_url, validate_source_url
from core.text_normalize import sha256_text

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CHANNELS_CONFIG_PATH = _REPO_ROOT / 'config' / 'discovery_channels.yaml'
_DISCOVERY_CACHE_DIRNAME = 'discovery_cache'
_CACHE_RETENTION_DAYS = 7


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _discovery_cache_root() -> Path:
    root = (_storage_root() / _DISCOVERY_CACHE_DIRNAME).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _save_temp_file(candidate_id: str, ext: str, raw_bytes: bytes) -> str:
    clean_cid = ''.join(ch for ch in candidate_id if ch.isalnum() or ch in ('-', '_'))
    clean_ext = (ext or '.html').lower()
    if clean_ext not in ('.html', '.htm', '.txt', '.docx', '.pdf'):
        clean_ext = '.html'
    cache_root = _discovery_cache_root()
    target = (cache_root / f'{clean_cid}{clean_ext}').resolve()
    if not target.is_relative_to(cache_root):
        raise EnterpriseServiceError(422, 'unsafe_storage_key', '临时缓存路径越界')
    target.write_bytes(raw_bytes)
    return f'{_DISCOVERY_CACHE_DIRNAME}/{clean_cid}{clean_ext}'


def _read_temp_file(storage_temp_key: Optional[str]) -> bytes:
    if not storage_temp_key or not str(storage_temp_key).strip():
        raise EnterpriseServiceError(409, 'candidate_cache_missing', '候选临时原文已清理，请重新抓取')
    base_root = _storage_root().resolve()
    cache_root = _discovery_cache_root()
    target = (base_root / str(storage_temp_key).strip()).resolve()
    if not target.is_relative_to(cache_root):
        raise EnterpriseServiceError(422, 'unsafe_storage_key', '候选缓存路径越界')
    if not target.is_file():
        raise EnterpriseServiceError(409, 'candidate_cache_missing', '候选临时原文不存在或已过期，请重新抓取')
    return target.read_bytes()


def _delete_temp_file(storage_temp_key: Optional[str]) -> bool:
    if not storage_temp_key or not str(storage_temp_key).strip():
        return False
    base_root = _storage_root().resolve()
    cache_root = (base_root / _DISCOVERY_CACHE_DIRNAME).resolve()
    try:
        target = (base_root / str(storage_temp_key).strip()).resolve()
        if not target.is_relative_to(cache_root):
            return False
        if target.is_file():
            target.unlink(missing_ok=True)
            return True
    except OSError:
        return False
    return False


_PENDING_DELETE_INFO_KEY = 'discovery_pending_deletes'
_PENDING_HOOK_INFO_KEY = 'discovery_delete_hook_installed'


def _ensure_commit_delete_hook(session: Session) -> None:
    if session.info.get(_PENDING_HOOK_INFO_KEY):
        return

    def _on_after_commit(sess: Session) -> None:
        flush_pending_cache_deletes(sess)

    def _on_after_rollback(sess: Session) -> None:
        sess.info.pop(_PENDING_DELETE_INFO_KEY, None)

    event.listen(session, 'after_commit', _on_after_commit)
    event.listen(session, 'after_rollback', _on_after_rollback)
    session.info[_PENDING_HOOK_INFO_KEY] = True


def _queue_temp_file_delete(session: Session, storage_temp_key: Optional[str]) -> None:
    """将待删除缓存文件登记到事务队列，严格延后至 commit 成功后物理删除。"""
    if not storage_temp_key or not str(storage_temp_key).strip():
        return
    _ensure_commit_delete_hook(session)
    pending: list[str] = session.info.setdefault(_PENDING_DELETE_INFO_KEY, [])
    clean_key = str(storage_temp_key).strip()
    if clean_key not in pending:
        pending.append(clean_key)


def flush_pending_cache_deletes(session: Session) -> int:
    """在事务提交后统一物理清理登记的临时缓存文件。"""
    pending = session.info.pop(_PENDING_DELETE_INFO_KEY, None) or []
    removed = 0
    for key in pending:
        if _delete_temp_file(key):
            removed += 1
    return removed


def cleanup_stale_discovery_cache(session: Session, *, days: int = _CACHE_RETENTION_DAYS) -> int:
    """清理超过保留期（默认 7 天）的非 pending 候选缓存与孤立临时文件（UTC 口径）。"""
    removed = 0
    cutoff_utc = datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))
    cutoff = cutoff_utc.replace(tzinfo=None)
    stale_rows = (
        session.query(PolicyDiscoveryCandidate)
        .filter(
            PolicyDiscoveryCandidate.status != 'pending',
            PolicyDiscoveryCandidate.storage_temp_key.is_not(None),
            PolicyDiscoveryCandidate.updated_at < cutoff,
        )
        .all()
    )
    for row in stale_rows:
        if _delete_temp_file(row.storage_temp_key):
            removed += 1
        row.storage_temp_key = None

    cache_root = _discovery_cache_root()
    active_keys = {
        str(r[0]).strip()
        for r in session.query(PolicyDiscoveryCandidate.storage_temp_key)
        .filter(
            PolicyDiscoveryCandidate.status == 'pending',
            PolicyDiscoveryCandidate.storage_temp_key.is_not(None),
        )
        .all()
        if r[0]
    }
    cutoff_ts = cutoff_utc.timestamp()
    for p in cache_root.iterdir():
        if not p.is_file():
            continue
        rel_key = f'{_DISCOVERY_CACHE_DIRNAME}/{p.name}'
        if rel_key in active_keys:
            continue
        try:
            if p.stat().st_mtime < cutoff_ts:
                p.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed


def load_discovery_channels(config_path: Optional[Path] = None) -> list[dict[str, Any]]:
    path = config_path or _CHANNELS_CONFIG_PATH
    if not path.is_file():
        return []
    raw = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    channels = raw.get('channels') if isinstance(raw, dict) else []
    if not isinstance(channels, list):
        return []
    out: list[dict[str, Any]] = []
    for item in channels:
        if not isinstance(item, dict):
            continue
        cid = str(item.get('channel_id') or '').strip()
        sid = str(item.get('source_id') or '').strip()
        list_url = str(item.get('list_url') or '').strip()
        if not cid or not sid or not list_url:
            continue
        out.append({
            'channel_id': cid,
            'source_id': sid,
            'source_name': str(item.get('source_name') or cid).strip(),
            'publisher': str(item.get('publisher') or '').strip() or None,
            'level': str(item.get('level') or 'national').strip(),
            'region_code': str(item.get('region_code') or '000000').strip(),
            'region_name': str(item.get('region_name') or '全国').strip(),
            'list_url': list_url,
            'default_policy_type': str(item.get('default_policy_type') or '产业扶持').strip(),
            'link_pattern': str(item.get('link_pattern') or '').strip() or None,
            'site_search_url': str(item.get('site_search_url') or '').strip() or None,
            'target_subjects': [
                str(x).strip()
                for x in (item.get('target_subjects') or [])
                if str(x).strip()
            ],
            'enabled': bool(item.get('enabled', True)),
        })
    return out


def sync_discovery_channel_sources(
    session: Session,
    *,
    channels: Optional[list[dict[str, Any]]] = None,
) -> dict[str, int]:
    """为启用中的官方栏目幂等补建 policy_sources 记录（已存在 source_id 绝对跳过不覆写）。"""
    ch_list = channels if channels is not None else load_discovery_channels()
    created = 0
    skipped = 0
    now = _utc_now()
    for ch in ch_list:
        if not ch.get('enabled', True):
            continue
        sid = ch['source_id']
        if session.get(PolicySource, sid) is not None:
            skipped += 1
            continue
        try:
            safe_url = validate_source_url(ch['list_url'])
        except SourceGuardError:
            skipped += 1
            continue
        session.add(PolicySource(
            source_id=sid,
            source_name=ch['source_name'],
            source_type='官方门户',
            publisher=ch.get('publisher'),
            source_url=safe_url,
            access_mode='official_fetch',
            level=ch.get('level') or 'national',
            region_scope=ch.get('region_name'),
            owner='system',
            status='active',
            update_frequency='每周',
            notes=f'栏目巡检自动对齐：{ch["channel_id"]}',
            origin='discovery_channel',
            created_at=now,
            updated_at=now,
        ))
        created += 1
    if created > 0:
        session.flush()
    return {'created': created, 'skipped': skipped}


def _match_existing_source_by_url(session: Session, url: str) -> Optional[PolicySource]:
    host = (urlparse(url).hostname or '').strip().lower()
    if not host:
        return None
    sources = session.query(PolicySource).filter(PolicySource.status != 'disabled').all()
    for src in sources:
        s_url = (src.source_url or '').strip()
        if not s_url:
            continue
        s_host = (urlparse(s_url).hostname or '').strip().lower()
        if s_host and s_host == host:
            return src
    return None


def ensure_official_domain_source(
    session: Session,
    url: str,
    *,
    preferred_source_id: Optional[str] = None,
    actor: Optional[dict[str, Any]] = None,
) -> PolicySource:
    """获取或按 *.gov.cn 域名自动幂等登记官方来源，避免入库报 404 source_not_found。"""
    if preferred_source_id and preferred_source_id.strip():
        sid = preferred_source_id.strip()
        src = session.get(PolicySource, sid)
        if src is None:
            raise EnterpriseServiceError(404, 'source_not_found', '关联的官方来源不存在，请先在来源台账中登记')
        if (src.status or 'active').strip() == 'disabled':
            raise EnterpriseServiceError(409, 'source_disabled', '关联的官方来源已停用，禁止导入')
        return src

    matched = _match_existing_source_by_url(session, url)
    if matched is not None:
        return matched

    safe_url = validate_source_url(url)
    parsed = urlparse(safe_url)
    host = (parsed.hostname or '').strip().lower()
    sid = f'SRC-GOV-{sha256_text(host)[:8].upper()}'
    existing = session.get(PolicySource, sid)
    if existing is not None:
        if (existing.status or 'active').strip() == 'disabled':
            raise EnterpriseServiceError(409, 'source_disabled', '该官方域名对应来源已停用，禁止导入')
        return existing

    now = _utc_now()
    portal_url = f'{parsed.scheme}://{host}/'
    src = PolicySource(
        source_id=sid,
        source_name=f'官方门户·{host}',
        source_type='官方门户',
        publisher=host,
        source_url=portal_url,
        access_mode='official_fetch',
        level='national' if host.endswith('.gov.cn') and host.count('.') == 2 else 'provincial',
        region_scope=None,
        owner='system',
        status='active',
        notes='单篇官方 URL 抓取自动登记官方域名来源',
        origin='discovery_url',
        created_at=now,
        updated_at=now,
    )
    session.add(src)
    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'admin'),
        role=str((actor or {}).get('role') or 'admin'),
        tenant_id=(actor or {}).get('tenant_id'),
        action='source_auto_register',
        target=f'source:{sid}',
        detail=json.dumps({'host': host, 'source_url': portal_url}, ensure_ascii=False),
        created_at=now,
    ))
    session.flush()
    return src


def _check_duplicate(
    session: Session,
    *,
    source_url: str,
    final_url: str,
    file_sha256: Optional[str],
    text_sha256: Optional[str],
) -> tuple[str, Optional[str]]:
    url_candidates = [u for u in {source_url.strip(), final_url.strip()} if u]
    if url_candidates:
        pol_hit = session.query(Policy.policy_id).filter(Policy.source_url.in_(url_candidates)).first()
        if pol_hit is not None:
            return 'duplicate_url', str(pol_hit[0])
        pf_url_hit = session.query(PolicyFile.policy_id).filter(PolicyFile.source_url.in_(url_candidates)).first()
        if pf_url_hit is not None:
            return 'duplicate_url', str(pf_url_hit[0])

    if file_sha256:
        pf_sha_hit = session.query(PolicyFile.policy_id).filter(PolicyFile.sha256 == file_sha256).first()
        if pf_sha_hit is not None:
            return 'duplicate_sha256', str(pf_sha_hit[0])

    if text_sha256:
        pol_txt_hit = session.query(Policy.policy_id).filter(Policy.raw_text_sha256 == text_sha256).first()
        if pol_txt_hit is not None:
            return 'duplicate_sha256', str(pol_txt_hit[0])

    return 'new', None


def _serialize_run(row: PolicyDiscoveryRun) -> dict[str, Any]:
    return {
        'run_id': row.run_id,
        'run_type': row.run_type,
        'channel_id': row.channel_id,
        'query_text': row.query_text,
        'status': row.status,
        'fetched_count': int(row.fetched_count or 0),
        'new_candidates_count': int(row.new_candidates_count or 0),
        'duplicate_count': int(row.duplicate_count or 0),
        'error_count': int(row.error_count or 0),
        'alerts': list(row.alerts_json or []),
        'triggered_by': row.triggered_by,
        'started_at': row.started_at.isoformat() if row.started_at else None,
        'finished_at': row.finished_at.isoformat() if row.finished_at else None,
    }


def _serialize_candidate(row: PolicyDiscoveryCandidate) -> dict[str, Any]:
    return {
        'candidate_id': row.candidate_id,
        'run_id': row.run_id,
        'discovery_mode': row.discovery_mode,
        'channel_id': row.channel_id,
        'source_id': row.source_id,
        'source_url': row.source_url,
        'final_url': row.final_url,
        'verification_status': row.verification_status,
        'verification_error': row.verification_error,
        'dup_status': row.dup_status,
        'duplicate_policy_id': row.duplicate_policy_id,
        'raw_ext': row.raw_ext,
        'file_sha256': row.file_sha256,
        'text_sha256': row.text_sha256,
        'has_cache': bool(row.storage_temp_key),
        'extracted_preview': row.extracted_preview,
        'title': row.title,
        'issuer': row.issuer,
        'document_no': row.document_no,
        'region_code': row.region_code,
        'region_name': row.region_name,
        'policy_type': row.policy_type,
        'industry_codes': list(row.industry_codes_json or []),
        'published_at': row.published_at,
        'effective_from': row.effective_from,
        'effective_to': row.effective_to,
        'deadline': row.deadline,
        'status': row.status,
        'imported_policy_id': row.imported_policy_id,
        'reviewed_by': row.reviewed_by,
        'reviewed_at': row.reviewed_at.isoformat() if row.reviewed_at else None,
        'created_at': row.created_at.isoformat() if row.created_at else None,
    }


def _notify_admins_new_candidates(session: Session, *, count: int, run_id: str) -> None:
    if count <= 0:
        return
    admins = session.query(User).filter(User.role == 'admin', User.is_active.is_(True)).all()
    for adm in admins:
        create_notification_safe(
            session,
            tenant_id=int(adm.tenant_id),
            recipient_user_id=int(adm.id),
            category='task_progress',
            title='重点地区政策巡检发现新候选',
            content=f'巡检批次新发现 {count} 条待确认政策候选，请前往「管理与复核 → 政策发现」核对入库。',
            related_type='policy',
            related_id=run_id,
            link_path='/admin/discovery',
            dedupe_key=f'discovery_patrol:{run_id}:u{adm.id}',
        )


def list_discovery_channels(session: Session) -> dict[str, Any]:
    channels = load_discovery_channels()
    src_map = {
        s.source_id: s
        for s in session.query(PolicySource).all()
    }
    items: list[dict[str, Any]] = []
    for ch in channels:
        src = src_map.get(ch['source_id'])
        items.append({
            **ch,
            'source_synced': src is not None,
            'last_check_status': src.last_check_status if src is not None else None,
            'last_checked_at': src.last_checked_at.isoformat() if (src and src.last_checked_at) else None,
        })
    return {'items': items, 'total': len(items)}


def run_channel_patrol(
    session: Session,
    *,
    channel_ids: Optional[list[str]] = None,
    limit_per_channel: int = 8,
    actor: Optional[dict[str, Any]] = None,
    resolver: Optional[Callable[[str], list[str]]] = None,
    http_client_factory: Optional[Callable[..., Any]] = None,
    channels_override: Optional[list[dict[str, Any]]] = None,
    run_type: str = 'channel_patrol',
) -> dict[str, Any]:
    """执行重点地区官方栏目巡检：安全抓列表 -> 抽详情链接 -> 验活抽正文 -> 查重 -> 入候选池。"""
    cleanup_stale_discovery_cache(session)
    all_channels = channels_override if channels_override is not None else load_discovery_channels()
    sync_discovery_channel_sources(session, channels=all_channels)

    enabled_channels = [ch for ch in all_channels if ch.get('enabled', True)]
    if channel_ids:
        wanted = [str(c).strip() for c in channel_ids if str(c).strip()]
        by_id = {ch['channel_id']: ch for ch in enabled_channels}
        missing = [c for c in wanted if c not in by_id]
        if missing:
            raise EnterpriseServiceError(422, 'invalid_channel_id', f'未找到已启用的栏目：{", ".join(missing)}')
        selected = [by_id[c] for c in wanted]
    else:
        selected = enabled_channels

    eff_limit = max(1, min(30, int(limit_per_channel or 8)))
    now = _utc_now()
    eff_run_type = 'scheduled_patrol' if run_type == 'scheduled_patrol' else 'channel_patrol'
    run_id = f'DRUN-{now.strftime("%Y%m%d%H%M%S")}-{uuid4().hex[:6].upper()}'
    run = PolicyDiscoveryRun(
        run_id=run_id,
        run_type=eff_run_type,
        channel_id=(selected[0]['channel_id'] if len(selected) == 1 else None),
        status='running',
        triggered_by=str((actor or {}).get('sub') or 'admin'),
        started_at=now,
    )
    session.add(run)
    session.flush()

    alerts: list[dict[str, Any]] = []
    fetched_count = 0
    new_cnt = 0
    dup_cnt = 0
    err_cnt = 0
    created_candidates: list[dict[str, Any]] = []

    skip_urls: set[str] = set()
    for s_url, f_url in (
        session.query(PolicyDiscoveryCandidate.source_url, PolicyDiscoveryCandidate.final_url)
        .filter(
            or_(
                PolicyDiscoveryCandidate.status.in_(('ignored', 'rejected')),
                and_(
                    PolicyDiscoveryCandidate.status == 'pending',
                    PolicyDiscoveryCandidate.discovery_mode != 'ai_discovery',
                ),
                PolicyDiscoveryCandidate.verification_status.in_(
                    ('anti_bot', 'ssrf_blocked', 'fake_ip', 'unsupported_mime')
                ),
            )
        )
        .all()
    ):
        if s_url and str(s_url).strip():
            skip_urls.add(str(s_url).strip())
        if f_url and str(f_url).strip():
            skip_urls.add(str(f_url).strip())
    for r in session.query(Policy.source_url).filter(Policy.source_url.is_not(None)).all():
        if r[0] and str(r[0]).strip():
            skip_urls.add(str(r[0]).strip())
    for r in session.query(PolicyFile.source_url).filter(PolicyFile.source_url.is_not(None)).all():
        if r[0] and str(r[0]).strip():
            skip_urls.add(str(r[0]).strip())

    pending_urls = set(skip_urls)
    pending_shas = {
        str(r[0]).strip()
        for r in session.query(PolicyDiscoveryCandidate.file_sha256)
        .filter(
            PolicyDiscoveryCandidate.status == 'pending',
            PolicyDiscoveryCandidate.discovery_mode != 'ai_discovery',
            PolicyDiscoveryCandidate.file_sha256.is_not(None),
        )
        .all()
        if r[0]
    }

    for ch in selected:
        list_res = safe_fetch_url(
            ch['list_url'],
            resolver=resolver,
            http_client_factory=http_client_factory,
        )
        src_row = session.get(PolicySource, ch['source_id'])
        if not list_res['ok']:
            err_cnt += 1
            alerts.append({
                'channel_id': ch['channel_id'],
                'url': ch['list_url'],
                'status': list_res['status'],
                'error': list_res['error'],
            })
            if src_row is not None:
                src_row.last_checked_at = _utc_now()
                src_row.last_check_status = 'http_error' if list_res['status'] == 'anti_bot' else list_res['status']
                src_row.last_check_error = list_res['error']
                src_row.updated_at = _utc_now()
            continue

        if src_row is not None:
            src_row.last_checked_at = _utc_now()
            src_row.last_check_status = 'ok'
            src_row.last_check_error = None
            src_row.last_success_at = _utc_now()
            src_row.updated_at = _utc_now()

        links = extract_channel_links(
            list_res['raw_bytes'],
            list_res['final_url'],
            link_pattern=ch.get('link_pattern'),
            limit=eff_limit,
        )
        for lk in links:
            detail_url = lk['url']
            if detail_url in pending_urls:
                dup_cnt += 1
                continue
            existing_pol = session.query(Policy.policy_id).filter(Policy.source_url == detail_url).first()
            if existing_pol is not None:
                dup_cnt += 1
                continue

            fetched_count += 1
            res = fetch_and_extract_policy(
                detail_url,
                anchor_text=lk.get('anchor_text') or '',
                default_region_code=ch['region_code'],
                default_region_name=ch['region_name'],
                default_policy_type=ch['default_policy_type'],
                resolver=resolver,
                http_client_factory=http_client_factory,
            )
            cid = f'DCAND-{uuid4().hex[:12].upper()}'
            cand_now = _utc_now()

            if not res['ok']:
                err_cnt += 1
                alerts.append({
                    'channel_id': ch['channel_id'],
                    'url': detail_url,
                    'status': res['verification_status'],
                    'error': res['verification_error'],
                })
                cand = PolicyDiscoveryCandidate(
                    candidate_id=cid,
                    run_id=run_id,
                    discovery_mode='channel_patrol',
                    channel_id=ch['channel_id'],
                    source_id=ch['source_id'],
                    source_url=detail_url,
                    final_url=res.get('final_url'),
                    verification_status=res['verification_status'],
                    verification_error=res['verification_error'],
                    dup_status='new',
                    raw_ext=res.get('raw_ext') or None,
                    title=(lk.get('anchor_text') or detail_url)[:500],
                    region_code=ch['region_code'],
                    region_name=ch['region_name'],
                    policy_type=ch['default_policy_type'],
                    status='rejected',
                    created_at=cand_now,
                    updated_at=cand_now,
                )
                session.add(cand)
                created_candidates.append(_serialize_candidate(cand))
                continue

            file_sha = res['file_sha256']
            text_sha = res['text_sha256']
            if file_sha in pending_shas:
                dup_cnt += 1
                continue

            dup_status, dup_pid = _check_duplicate(
                session,
                source_url=detail_url,
                final_url=res['final_url'],
                file_sha256=file_sha,
                text_sha256=text_sha,
            )
            meta = res['metadata']
            if dup_status != 'new':
                dup_cnt += 1
                cand = PolicyDiscoveryCandidate(
                    candidate_id=cid,
                    run_id=run_id,
                    discovery_mode='channel_patrol',
                    channel_id=ch['channel_id'],
                    source_id=ch['source_id'],
                    source_url=detail_url,
                    final_url=res['final_url'],
                    verification_status='verified',
                    dup_status=dup_status,
                    duplicate_policy_id=dup_pid,
                    raw_ext=res['raw_ext'],
                    file_sha256=file_sha,
                    text_sha256=text_sha,
                    storage_temp_key=None,
                    extracted_preview=res['extracted_preview'],
                    title=meta.get('title'),
                    issuer=meta.get('issuer') or ch.get('publisher'),
                    document_no=meta.get('document_no'),
                    region_code=meta.get('region_code'),
                    region_name=meta.get('region_name'),
                    policy_type=meta.get('policy_type'),
                    published_at=meta.get('published_at'),
                    deadline=meta.get('deadline'),
                    status='ignored',
                    created_at=cand_now,
                    updated_at=cand_now,
                )
                session.add(cand)
                created_candidates.append(_serialize_candidate(cand))
                continue

            temp_key = _save_temp_file(cid, res['raw_ext'], res['raw_bytes'])
            pending_urls.add(detail_url)
            if file_sha:
                pending_shas.add(file_sha)
            new_cnt += 1
            cand = PolicyDiscoveryCandidate(
                candidate_id=cid,
                run_id=run_id,
                discovery_mode='channel_patrol',
                channel_id=ch['channel_id'],
                source_id=ch['source_id'],
                source_url=detail_url,
                final_url=res['final_url'],
                verification_status='verified',
                dup_status='new',
                raw_ext=res['raw_ext'],
                file_sha256=file_sha,
                text_sha256=text_sha,
                storage_temp_key=temp_key,
                extracted_preview=res['extracted_preview'],
                title=meta.get('title'),
                issuer=meta.get('issuer') or ch.get('publisher'),
                document_no=meta.get('document_no'),
                region_code=meta.get('region_code'),
                region_name=meta.get('region_name'),
                policy_type=meta.get('policy_type'),
                published_at=meta.get('published_at'),
                deadline=meta.get('deadline'),
                status='pending',
                created_at=cand_now,
                updated_at=cand_now,
            )
            session.add(cand)
            created_candidates.append(_serialize_candidate(cand))

    run.fetched_count = fetched_count
    run.new_candidates_count = new_cnt
    run.duplicate_count = dup_cnt
    run.error_count = err_cnt
    run.alerts_json = alerts
    if err_cnt == 0:
        run.status = 'completed'
    elif new_cnt > 0 or dup_cnt > 0:
        run.status = 'partial_failed'
    else:
        run.status = 'failed'
    run.finished_at = _utc_now()

    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'admin'),
        role=str((actor or {}).get('role') or 'admin'),
        tenant_id=(actor or {}).get('tenant_id'),
        action='policy_discovery_patrol',
        target=f'discovery_run:{run_id}',
        detail=json.dumps({
            'channels': len(selected),
            'fetched': fetched_count,
            'new_candidates': new_cnt,
            'duplicates': dup_cnt,
            'errors': err_cnt,
        }, ensure_ascii=False),
        created_at=run.finished_at,
    ))
    session.flush()
    _notify_admins_new_candidates(session, count=new_cnt, run_id=run_id)
    return {
        'run': _serialize_run(run),
        'candidates': created_candidates,
    }


def list_discovery_runs(session: Session, *, limit: int = 20) -> dict[str, Any]:
    eff_limit = max(1, min(100, int(limit or 20)))
    rows = (
        session.query(PolicyDiscoveryRun)
        .order_by(PolicyDiscoveryRun.id.desc())
        .limit(eff_limit)
        .all()
    )
    return {'items': [_serialize_run(r) for r in rows], 'total': len(rows)}


def _get_own_ai_run_ids(session: Session, owner_sub: str) -> list[str]:
    clean = (owner_sub or '').strip()
    if not clean:
        return []
    return [
        str(r[0])
        for r in session.query(PolicyDiscoveryRun.run_id)
        .filter(
            PolicyDiscoveryRun.run_type == 'ai_discovery',
            PolicyDiscoveryRun.triggered_by == clean,
        )
        .all()
        if r[0]
    ]


def clear_ai_pending_candidates(session: Session, *, owner_sub: Optional[str]) -> int:
    """按发起管理员归属清理未入库 AI 临时候选（不自行 commit；缓存在 commit 后物理删除）。"""
    clean_owner = (owner_sub or '').strip()
    if not clean_owner:
        return 0
    own_run_ids = _get_own_ai_run_ids(session, clean_owner)
    if not own_run_ids:
        return 0
    rows = (
        session.query(PolicyDiscoveryCandidate)
        .filter(
            PolicyDiscoveryCandidate.discovery_mode == 'ai_discovery',
            PolicyDiscoveryCandidate.status == 'pending',
            PolicyDiscoveryCandidate.run_id.in_(own_run_ids),
        )
        .all()
    )
    for row in rows:
        _queue_temp_file_delete(session, row.storage_temp_key)
        session.delete(row)
    if rows:
        session.flush()
    return len(rows)


def list_discovery_candidates(
    session: Session,
    *,
    status: Optional[str] = None,
    region_code: Optional[str] = None,
    discovery_mode: Optional[str] = None,
    verification_status: Optional[str] = None,
    dup_status: Optional[str] = None,
    current_user_sub: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    eff_page = max(1, int(page or 1))
    eff_size = max(1, min(100, int(page_size or 20)))
    clean_sub = (current_user_sub or '').strip() or None
    own_ai_run_ids = _get_own_ai_run_ids(session, clean_sub) if clean_sub else []

    query = session.query(PolicyDiscoveryCandidate)
    if clean_sub:
        if own_ai_run_ids:
            query = query.filter(
                or_(
                    PolicyDiscoveryCandidate.discovery_mode != 'ai_discovery',
                    PolicyDiscoveryCandidate.status != 'pending',
                    PolicyDiscoveryCandidate.run_id.in_(own_ai_run_ids),
                )
            )
        else:
            query = query.filter(
                or_(
                    PolicyDiscoveryCandidate.discovery_mode != 'ai_discovery',
                    PolicyDiscoveryCandidate.status != 'pending',
                )
            )
    if status and status.strip():
        query = query.filter(PolicyDiscoveryCandidate.status == status.strip())
    if region_code and region_code.strip():
        query = query.filter(PolicyDiscoveryCandidate.region_code == region_code.strip())
    if discovery_mode and discovery_mode.strip():
        query = query.filter(PolicyDiscoveryCandidate.discovery_mode == discovery_mode.strip())
    if verification_status and verification_status.strip():
        query = query.filter(PolicyDiscoveryCandidate.verification_status == verification_status.strip())
    if dup_status and dup_status.strip():
        query = query.filter(PolicyDiscoveryCandidate.dup_status == dup_status.strip())

    total = int(query.count())
    offset = (eff_page - 1) * eff_size
    rows = (
        query.order_by(PolicyDiscoveryCandidate.id.desc())
        .offset(offset)
        .limit(eff_size)
        .all()
    )
    ignored_count = int(
        session.query(PolicyDiscoveryCandidate)
        .filter(
            PolicyDiscoveryCandidate.status == 'ignored',
            PolicyDiscoveryCandidate.dup_status == 'new',
        )
        .count()
    )
    if clean_sub and own_ai_run_ids:
        ai_pending_count = int(
            session.query(PolicyDiscoveryCandidate)
            .filter(
                PolicyDiscoveryCandidate.discovery_mode == 'ai_discovery',
                PolicyDiscoveryCandidate.status == 'pending',
                PolicyDiscoveryCandidate.run_id.in_(own_ai_run_ids),
            )
            .count()
        )
    else:
        ai_pending_count = 0

    return {
        'items': [_serialize_candidate(r) for r in rows],
        'total': total,
        'page': eff_page,
        'page_size': eff_size,
        'ignored_count': ignored_count,
        'ai_pending_count': ai_pending_count,
    }


def fetch_single_url_preview(
    session: Session,
    *,
    url: str,
    source_id: Optional[str] = None,
    region_code: Optional[str] = None,
    policy_type: Optional[str] = None,
    actor: Optional[dict[str, Any]] = None,
    resolver: Optional[Callable[[str], list[str]]] = None,
    http_client_factory: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    """单篇官方 URL 直抓验活、正文抽取、SHA256 查重与临时候选缓存生成。"""
    try:
        clean_url = validate_source_url(url)
    except SourceGuardError as exc:
        raise EnterpriseServiceError(exc.status_code, exc.code, exc.message) from exc

    matched_src: Optional[PolicySource] = None
    if source_id and source_id.strip():
        matched_src = session.get(PolicySource, source_id.strip())
        if matched_src is None:
            raise EnterpriseServiceError(404, 'source_not_found', '关联的官方来源不存在')
        if (matched_src.status or 'active').strip() == 'disabled':
            raise EnterpriseServiceError(409, 'source_disabled', '关联的官方来源已停用')
    else:
        matched_src = _match_existing_source_by_url(session, clean_url)

    eff_rc = (region_code or '').strip() or None
    eff_rname: Optional[str] = None
    if eff_rc:
        reg = session.get(Region, eff_rc)
        if reg is None:
            raise EnterpriseServiceError(422, 'invalid_region_code', '地区编码不在标准字典中')
        eff_rname = reg.region_name

    eff_pt = (policy_type or '').strip() or None
    if eff_pt and eff_pt not in ALLOWED_POLICY_TYPES:
        raise EnterpriseServiceError(422, 'invalid_policy_type', '政策类型不在受控词典中')

    now = _utc_now()
    run_id = f'DRUN-URL-{now.strftime("%Y%m%d%H%M%S")}-{uuid4().hex[:6].upper()}'
    run = PolicyDiscoveryRun(
        run_id=run_id,
        run_type='url_fetch',
        query_text=clean_url[:250],
        status='running',
        triggered_by=str((actor or {}).get('sub') or 'admin'),
        started_at=now,
    )
    session.add(run)
    session.flush()

    res = fetch_and_extract_policy(
        clean_url,
        default_region_code=eff_rc,
        default_region_name=eff_rname,
        default_policy_type=eff_pt,
        resolver=resolver,
        http_client_factory=http_client_factory,
    )
    cid = f'DCAND-{uuid4().hex[:12].upper()}'

    if not res['ok']:
        run.fetched_count = 1
        run.error_count = 1
        run.status = 'failed'
        run.alerts_json = [{'url': clean_url, 'status': res['verification_status'], 'error': res['verification_error']}]
        run.finished_at = _utc_now()
        cand = PolicyDiscoveryCandidate(
            candidate_id=cid,
            run_id=run_id,
            discovery_mode='url_import',
            source_id=matched_src.source_id if matched_src else None,
            source_url=clean_url,
            final_url=res.get('final_url'),
            verification_status=res['verification_status'],
            verification_error=res['verification_error'],
            dup_status='new',
            raw_ext=res.get('raw_ext') or None,
            region_code=eff_rc,
            region_name=eff_rname,
            policy_type=eff_pt,
            status='rejected',
            created_at=now,
            updated_at=now,
        )
        session.add(cand)
        session.flush()
        return {
            'ok': False,
            'candidate_id': cid,
            'run_id': run_id,
            'verification_status': res['verification_status'],
            'verification_error': res['verification_error'],
            'dup_status': 'new',
            'duplicate_policy_id': None,
            'candidate': _serialize_candidate(cand),
        }

    existing_pending = (
        session.query(PolicyDiscoveryCandidate)
        .filter(
            PolicyDiscoveryCandidate.status == 'pending',
            or_(
                PolicyDiscoveryCandidate.source_url == clean_url,
                PolicyDiscoveryCandidate.final_url == clean_url,
            ),
        )
        .order_by(PolicyDiscoveryCandidate.id.desc())
        .first()
    )
    dup_status, dup_pid = _check_duplicate(
        session,
        source_url=clean_url,
        final_url=res['final_url'],
        file_sha256=res['file_sha256'],
        text_sha256=res['text_sha256'],
    )
    meta = res['metadata']
    target_cid = existing_pending.candidate_id if existing_pending is not None else cid
    old_key = existing_pending.storage_temp_key if existing_pending is not None else None

    if dup_status != 'new':
        temp_key = None
        cand_status = 'ignored'
        run.duplicate_count = 1
        if old_key:
            _queue_temp_file_delete(session, old_key)
    else:
        temp_key = _save_temp_file(target_cid, res['raw_ext'], res['raw_bytes'])
        cand_status = 'pending'
        run.new_candidates_count = 1
        if old_key and old_key != temp_key:
            _queue_temp_file_delete(session, old_key)

    run.fetched_count = 1
    run.status = 'completed'
    run.finished_at = _utc_now()

    if existing_pending is not None:
        existing_pending.run_id = run_id
        existing_pending.source_id = matched_src.source_id if matched_src else existing_pending.source_id
        existing_pending.source_url = clean_url
        existing_pending.final_url = res['final_url']
        existing_pending.verification_status = 'verified'
        existing_pending.dup_status = dup_status
        existing_pending.duplicate_policy_id = dup_pid
        existing_pending.raw_ext = res['raw_ext']
        existing_pending.file_sha256 = res['file_sha256']
        existing_pending.text_sha256 = res['text_sha256']
        existing_pending.storage_temp_key = temp_key
        existing_pending.extracted_preview = res['extracted_preview']
        existing_pending.title = meta.get('title')
        existing_pending.issuer = meta.get('issuer') or (matched_src.publisher if matched_src else None)
        existing_pending.document_no = meta.get('document_no')
        existing_pending.region_code = meta.get('region_code') or eff_rc or '000000'
        existing_pending.region_name = meta.get('region_name') or eff_rname
        existing_pending.policy_type = meta.get('policy_type') or eff_pt or '产业扶持'
        existing_pending.published_at = meta.get('published_at')
        existing_pending.deadline = meta.get('deadline')
        existing_pending.status = cand_status
        existing_pending.updated_at = _utc_now()
        cand = existing_pending
    else:
        cand = PolicyDiscoveryCandidate(
            candidate_id=target_cid,
            run_id=run_id,
            discovery_mode='url_import',
            source_id=matched_src.source_id if matched_src else None,
            source_url=clean_url,
            final_url=res['final_url'],
            verification_status='verified',
            dup_status=dup_status,
            duplicate_policy_id=dup_pid,
            raw_ext=res['raw_ext'],
            file_sha256=res['file_sha256'],
            text_sha256=res['text_sha256'],
            storage_temp_key=temp_key,
            extracted_preview=res['extracted_preview'],
            title=meta.get('title'),
            issuer=meta.get('issuer') or (matched_src.publisher if matched_src else None),
            document_no=meta.get('document_no'),
            region_code=meta.get('region_code') or eff_rc or '000000',
            region_name=meta.get('region_name') or eff_rname,
            policy_type=meta.get('policy_type') or eff_pt or '产业扶持',
            published_at=meta.get('published_at'),
            deadline=meta.get('deadline'),
            status=cand_status,
            created_at=now,
            updated_at=now,
        )
        session.add(cand)
    session.flush()
    return {
        'ok': True,
        'candidate_id': target_cid,
        'run_id': run_id,
        'verification_status': 'verified',
        'verification_error': None,
        'dup_status': dup_status,
        'duplicate_policy_id': dup_pid,
        'candidate': _serialize_candidate(cand),
    }


def _import_single_candidate(
    session: Session,
    cand: PolicyDiscoveryCandidate,
    *,
    overrides: dict[str, Any],
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    if cand.verification_status != 'verified':
        raise EnterpriseServiceError(
            422, 'candidate_not_verified',
            cand.verification_error or '该候选未通过官方验活与抽取校验，禁止入库',
        )
    if cand.status == 'imported':
        raise EnterpriseServiceError(409, 'candidate_already_imported', '该候选已入库，请勿重复提交')
    if cand.status in ('ignored', 'rejected') or cand.dup_status != 'new':
        raise EnterpriseServiceError(409, 'candidate_not_pending', '该候选已忽略或属于重复政策，无法入库')

    raw_bytes = _read_temp_file(cand.storage_temp_key)
    target_url = cand.final_url or cand.source_url or ''
    src = ensure_official_domain_source(
        session,
        target_url,
        preferred_source_id=(overrides.get('source_id') or cand.source_id),
        actor=actor,
    )

    title = str(overrides.get('title') or cand.title or '').strip()
    region_code = str(overrides.get('region_code') or cand.region_code or '').strip()
    policy_type = str(overrides.get('policy_type') or cand.policy_type or '').strip()
    ind_codes = overrides.get('industry_codes')
    if ind_codes is None:
        ind_codes = list(cand.industry_codes_json or [])

    res = import_manual_policy(
        session,
        raw_bytes=raw_bytes,
        ext=cand.raw_ext or '.html',
        title=title,
        source_id=src.source_id,
        region_code=region_code,
        policy_type=policy_type,
        industry_codes=ind_codes,
        issuer=(overrides.get('issuer') if overrides.get('issuer') is not None else cand.issuer),
        document_no=(overrides.get('document_no') if overrides.get('document_no') is not None else cand.document_no),
        published_at=(overrides.get('published_at') if overrides.get('published_at') is not None else cand.published_at),
        effective_from=(overrides.get('effective_from') if overrides.get('effective_from') is not None else cand.effective_from),
        effective_to=(overrides.get('effective_to') if overrides.get('effective_to') is not None else cand.effective_to),
        deadline=(overrides.get('deadline') if overrides.get('deadline') is not None else cand.deadline),
        status=str(overrides.get('status') or 'active'),
        source_url=target_url or None,
        actor=actor,
        allow_verified_pdf=True,
    )

    now = _utc_now()
    old_key = cand.storage_temp_key
    reg_row = session.get(Region, region_code) if region_code else None
    cand.status = 'imported'
    cand.imported_policy_id = res['policy']['policy_id']
    cand.source_id = src.source_id
    cand.title = title
    cand.region_code = region_code
    if reg_row is not None:
        cand.region_name = reg_row.region_name
    cand.policy_type = policy_type
    cand.reviewed_by = str((actor or {}).get('sub') or 'admin')
    cand.reviewed_at = now
    cand.updated_at = now
    cand.storage_temp_key = None
    session.flush()
    _queue_temp_file_delete(session, old_key)
    return res


def import_url_candidate(
    session: Session,
    *,
    candidate_id: str,
    overrides: Optional[dict[str, Any]] = None,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """基于后端签发的 candidate_id 确认单篇 URL 候选入库并即时清理缓存。"""
    clean_cid = (candidate_id or '').strip()
    cand = (
        session.query(PolicyDiscoveryCandidate)
        .filter(PolicyDiscoveryCandidate.candidate_id == clean_cid)
        .first()
    )
    if cand is None:
        raise EnterpriseServiceError(404, 'candidate_not_found', '未找到对应的抓取预览候选，请重新抓取')
    return _import_single_candidate(session, cand, overrides=dict(overrides or {}), actor=actor)


def batch_import_candidates(
    session: Session,
    *,
    items: list[dict[str, Any]],
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """候选池勾选批量入库：逐条 SAVEPOINT，遇到 SHA 并发冲突标 duplicate_sha256 并继续。"""
    imported: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for entry in items:
        cid = str(entry.get('candidate_id') or '').strip()
        if not cid:
            errors.append({'candidate_id': '', 'code': 'required_field_missing', 'message': '缺少 candidate_id'})
            continue
        cand = (
            session.query(PolicyDiscoveryCandidate)
            .filter(PolicyDiscoveryCandidate.candidate_id == cid)
            .first()
        )
        if cand is None:
            errors.append({'candidate_id': cid, 'code': 'candidate_not_found', 'message': '候选不存在'})
            continue

        try:
            with session.begin_nested():
                res = _import_single_candidate(session, cand, overrides=entry, actor=actor)
            imported.append({
                'candidate_id': cid,
                'policy_id': res['policy']['policy_id'],
                'title': res['policy']['title'],
                'clause_count': res['clause_count'],
            })
        except EnterpriseServiceError as exc:
            if exc.code == 'duplicate_policy_file':
                old_key = cand.storage_temp_key
                cand.dup_status = 'duplicate_sha256'
                cand.status = 'ignored'
                cand.storage_temp_key = None
                cand.reviewed_by = str((actor or {}).get('sub') or 'admin')
                cand.reviewed_at = _utc_now()
                cand.updated_at = _utc_now()
                session.flush()
                _queue_temp_file_delete(session, old_key)
                duplicates.append({'candidate_id': cid, 'code': exc.code, 'message': exc.message})
            else:
                errors.append({'candidate_id': cid, 'code': exc.code, 'message': exc.message})

    return {
        'imported_count': len(imported),
        'duplicate_count': len(duplicates),
        'error_count': len(errors),
        'imported': imported,
        'duplicates': duplicates,
        'errors': errors,
    }


def ignore_candidate(
    session: Session,
    *,
    candidate_id: str,
    status: str = 'ignored',
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    clean_cid = (candidate_id or '').strip()
    cand = (
        session.query(PolicyDiscoveryCandidate)
        .filter(PolicyDiscoveryCandidate.candidate_id == clean_cid)
        .first()
    )
    if cand is None:
        raise EnterpriseServiceError(404, 'candidate_not_found', '未找到指定的候选记录')
    if cand.status == 'imported':
        raise EnterpriseServiceError(409, 'candidate_already_imported', '已入库的候选不能再忽略')

    target_status = 'rejected' if status == 'rejected' else 'ignored'
    now = _utc_now()
    old_key = cand.storage_temp_key
    cand.status = target_status
    cand.storage_temp_key = None
    cand.reviewed_by = str((actor or {}).get('sub') or 'admin')
    cand.reviewed_at = now
    cand.updated_at = now
    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'admin'),
        role=str((actor or {}).get('role') or 'admin'),
        tenant_id=(actor or {}).get('tenant_id'),
        action='policy_discovery_ignore',
        target=f'candidate:{clean_cid}',
        detail=json.dumps({'status': target_status, 'source_url': cand.source_url}, ensure_ascii=False),
        created_at=now,
    ))
    session.flush()
    _queue_temp_file_delete(session, old_key)
    return _serialize_candidate(cand)


def batch_ignore_candidates(
    session: Session,
    *,
    candidate_ids: list[str],
    status: str = 'ignored',
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """批量标记候选为「不再推荐（ignored）」或「rejected」，已入库或缺失记录自动跳过。"""
    target_status = 'rejected' if status == 'rejected' else 'ignored'
    now = _utc_now()
    actor_name = str((actor or {}).get('sub') or 'admin')
    actor_role = str((actor or {}).get('role') or 'admin')
    actor_tid = (actor or {}).get('tenant_id')

    seen: set[str] = set()
    clean_ids: list[str] = []
    for raw_id in candidate_ids or []:
        cid = str(raw_id or '').strip()
        if cid and cid not in seen:
            seen.add(cid)
            clean_ids.append(cid)

    items: list[dict[str, Any]] = []
    skipped = 0
    for cid in clean_ids:
        cand = (
            session.query(PolicyDiscoveryCandidate)
            .filter(PolicyDiscoveryCandidate.candidate_id == cid)
            .first()
        )
        if cand is None or cand.status == 'imported':
            skipped += 1
            continue
        old_key = cand.storage_temp_key
        cand.status = target_status
        cand.storage_temp_key = None
        cand.reviewed_by = actor_name
        cand.reviewed_at = now
        cand.updated_at = now
        _queue_temp_file_delete(session, old_key)
        items.append(_serialize_candidate(cand))

    session.add(AuditLog(
        user_name=actor_name,
        role=actor_role,
        tenant_id=actor_tid,
        action='policy_discovery_batch_ignore',
        target='discovery_candidates:batch',
        detail=json.dumps({
            'status': target_status,
            'ignored_count': len(items),
            'skipped_count': skipped,
            'candidate_ids': [i['candidate_id'] for i in items],
        }, ensure_ascii=False),
        created_at=now,
    ))
    session.flush()
    return {
        'ignored_count': len(items),
        'skipped_count': skipped,
        'items': items,
    }


def restore_candidate(
    session: Session,
    *,
    candidate_id: str,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """撤回单条「不再推荐」记录：物理移除屏蔽行并写 policy_discovery_unblock 审计。"""
    clean_cid = (candidate_id or '').strip()
    cand = (
        session.query(PolicyDiscoveryCandidate)
        .filter(PolicyDiscoveryCandidate.candidate_id == clean_cid)
        .first()
    )
    if cand is None:
        raise EnterpriseServiceError(404, 'candidate_not_found', '未找到指定的候选记录')
    if cand.status != 'ignored':
        raise EnterpriseServiceError(409, 'candidate_not_ignored', '仅支持撤回「已不再推荐」状态的记录')

    now = _utc_now()
    old_key = cand.storage_temp_key
    src_url = cand.source_url
    title = cand.title
    session.add(AuditLog(
        user_name=str((actor or {}).get('sub') or 'admin'),
        role=str((actor or {}).get('role') or 'admin'),
        tenant_id=(actor or {}).get('tenant_id'),
        action='policy_discovery_unblock',
        target=f'candidate:{clean_cid}',
        detail=json.dumps({'source_url': src_url, 'title': title}, ensure_ascii=False),
        created_at=now,
    ))
    _queue_temp_file_delete(session, old_key)
    session.delete(cand)
    session.flush()
    return {
        'ok': True,
        'candidate_id': clean_cid,
        'source_url': src_url,
        'title': title,
    }


def batch_restore_candidates(
    session: Session,
    *,
    candidate_ids: list[str],
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """批量撤回「不再推荐」记录：物理移除屏蔽行并逐条写 policy_discovery_unblock 审计。"""
    now = _utc_now()
    actor_name = str((actor or {}).get('sub') or 'admin')
    actor_role = str((actor or {}).get('role') or 'admin')
    actor_tid = (actor or {}).get('tenant_id')

    seen: set[str] = set()
    clean_ids: list[str] = []
    for raw_id in candidate_ids or []:
        cid = str(raw_id or '').strip()
        if cid and cid not in seen:
            seen.add(cid)
            clean_ids.append(cid)

    restored_ids: list[str] = []
    skipped = 0
    for cid in clean_ids:
        cand = (
            session.query(PolicyDiscoveryCandidate)
            .filter(PolicyDiscoveryCandidate.candidate_id == cid)
            .first()
        )
        if cand is None or cand.status != 'ignored':
            skipped += 1
            continue
        session.add(AuditLog(
            user_name=actor_name,
            role=actor_role,
            tenant_id=actor_tid,
            action='policy_discovery_unblock',
            target=f'candidate:{cid}',
            detail=json.dumps({'source_url': cand.source_url, 'title': cand.title}, ensure_ascii=False),
            created_at=now,
        ))
        _queue_temp_file_delete(session, cand.storage_temp_key)
        session.delete(cand)
        restored_ids.append(cid)

    session.flush()
    return {
        'restored_count': len(restored_ids),
        'skipped_count': skipped,
        'restored_ids': restored_ids,
    }


def _acquire_scheduler_redis_lock(ttl_seconds: int) -> bool:
    """可选 Redis 分布式防重入锁；未配置或连接失败时不阻断单实例 DB 锁。"""
    redis_url = (os.environ.get('REDIS_URL') or '').strip()
    if not redis_url:
        return True
    try:
        import redis  # type: ignore
        client = redis.from_url(redis_url, socket_connect_timeout=2, socket_timeout=2)
        try:
            return bool(client.set('policyguard:discovery:scheduled_patrol', '1', nx=True, ex=max(60, int(ttl_seconds))))
        finally:
            client.close()
    except Exception:
        return True


def run_scheduled_patrol(
    session_factory: Any,
    *,
    interval_hours: Optional[float] = None,
    limit_per_channel: int = 8,
    include_update_check: bool = True,
    update_check_limit: Optional[int] = None,
    resolver: Optional[Callable[[str], list[str]]] = None,
    http_client_factory: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    """C9.6b / C9.20 · 轻量定时栏目巡检与官网更新检测（DB 周期防重入 + 可选 Redis 分布式锁）。"""
    raw_hours = os.environ.get('DISCOVERY_SCHEDULE_INTERVAL_HOURS', '24')
    try:
        eff_hours = float(interval_hours if interval_hours is not None else raw_hours)
    except (TypeError, ValueError):
        eff_hours = 24.0
    eff_hours = max(0.05, eff_hours)
    interval_delta = timedelta(hours=eff_hours)

    with session_factory() as session:
        now = _utc_now()
        running_row = (
            session.query(PolicyDiscoveryRun)
            .filter(
                PolicyDiscoveryRun.run_type == 'scheduled_patrol',
                PolicyDiscoveryRun.status == 'running',
                PolicyDiscoveryRun.started_at >= (now - timedelta(hours=2)),
            )
            .order_by(PolicyDiscoveryRun.id.desc())
            .first()
        )
        if running_row is not None:
            return {'skipped': True, 'reason': 'already_running', 'run_id': running_row.run_id}

        latest_row = (
            session.query(PolicyDiscoveryRun)
            .filter(PolicyDiscoveryRun.run_type == 'scheduled_patrol')
            .order_by(PolicyDiscoveryRun.id.desc())
            .first()
        )
        if latest_row is not None and latest_row.started_at is not None:
            if (now - latest_row.started_at) < interval_delta:
                return {'skipped': True, 'reason': 'within_interval', 'run_id': latest_row.run_id}

        if not _acquire_scheduler_redis_lock(max(60, int(eff_hours * 1800))):
            return {'skipped': True, 'reason': 'redis_locked'}

        res = run_channel_patrol(
            session,
            limit_per_channel=limit_per_channel,
            actor={'sub': 'scheduler', 'role': 'admin'},
            resolver=resolver,
            http_client_factory=http_client_factory,
            run_type='scheduled_patrol',
        )
        session.commit()
        flush_pending_cache_deletes(session)

        if update_check_limit is None:
            raw_upd_limit = os.environ.get('DISCOVERY_SCHEDULE_UPDATE_CHECK_LIMIT', '30')
            try:
                eff_upd_limit = int(raw_upd_limit)
            except (TypeError, ValueError):
                eff_upd_limit = 30
        else:
            eff_upd_limit = int(update_check_limit)

        update_check_summary: dict[str, Any] = {
            'skipped': True,
            'checked': 0,
            'updated': 0,
            'unchanged': 0,
            'already_recorded': 0,
            'failed': 0,
        }
        if include_update_check and eff_upd_limit > 0:
            try:
                from backend.services import policy_update as policy_update_svc

                upd_res = policy_update_svc.check_policies_official_updates_batch(
                    session,
                    limit=eff_upd_limit,
                    actor={'sub': 'scheduler', 'role': 'admin'},
                    resolver=resolver,
                    http_client_factory=http_client_factory,
                )
                session.commit()
                update_check_summary = {
                    'skipped': False,
                    'checked': int(upd_res.get('checked', 0)),
                    'updated': int(upd_res.get('updated', 0)),
                    'unchanged': int(upd_res.get('unchanged', 0)),
                    'already_recorded': int(upd_res.get('already_recorded', 0)),
                    'failed': int(upd_res.get('failed', 0)),
                }
            except Exception as exc:
                session.rollback()
                update_check_summary = {
                    'skipped': False,
                    'error': type(exc).__name__,
                    'checked': 0,
                    'updated': 0,
                    'unchanged': 0,
                    'already_recorded': 0,
                    'failed': 1,
                }

        return {'skipped': False, 'run': res['run'], 'update_check': update_check_summary}
