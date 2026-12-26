# -*- coding: utf-8 -*-
"""C9.19 · 官网政策版本变更自动检测与只增不改版本链服务。

红线：
1. 绝不静默覆盖旧版政策正文、文件或条款；检测到官网正文哈希变化时严格新建修订版 Policy；
2. 旧版仅当 status=='active' 时置为 'superseded'，并更新 last_verified_at；
3. 落盘文件 origin='manual_import'、extracted_sha256 == sha256，100% 兼容 core/citation_gate.py 检查 11–15；
4. 仅向已将旧版加入 WatchlistItem 的对应租户活跃用户推送 category='policy_change' 站内提醒，严格租户隔离；
5. 库模块严禁向标准输出打印调试信息。
"""
from __future__ import annotations

from datetime import datetime
import json
from typing import Any, Optional
from uuid import uuid4

from sqlalchemy.orm import Session

from backend.models import (
    AuditLog,
    Policy,
    PolicyClause,
    PolicyFile,
    PolicyIndustry,
    User,
    WatchlistItem,
)
from backend.services.calendar import parse_iso_date
from backend.services.enterprise import EnterpriseServiceError
from backend.services.notifications import create_notification_safe
from backend.services.policy import (
    _MIME_BY_EXT,
    _storage_root,
    clean_policy_title,
)
from core.clause_diff import compute_clause_diff
from core.matching import infer_eligible_subjects
from core.policy_fetcher import fetch_and_extract_policy
from core.source_guard import SourceGuardError, split_text_into_clauses, validate_source_url
from core.text_normalize import extract_text_bj27, sha256_bytes, sha256_text


def _notify_watchlist_tenants_policy_updated(
    session: Session,
    *,
    old_policy: Policy,
    new_policy_id: str,
    diff_summary: dict[str, int],
) -> int:
    """按租户隔离向已关注旧版政策的租户活跃用户发送站内变更提醒。"""
    tenant_rows = (
        session.query(WatchlistItem.tenant_id)
        .filter(WatchlistItem.policy_id == old_policy.policy_id)
        .distinct()
        .all()
    )
    tenant_ids = sorted({int(r[0]) for r in tenant_rows if r and r[0] is not None})
    if not tenant_ids:
        return 0

    clean_title = clean_policy_title(old_policy.title) or old_policy.title or '关注政策'
    mod_n = int(diff_summary.get('modified') or 0)
    add_n = int(diff_summary.get('added') or 0)
    rem_n = int(diff_summary.get('removed') or 0)
    notif_title = f'关注政策官网已更新：{clean_title}'
    notif_content = (
        f'您关注的政策《{clean_title}》官网原文已发生变更'
        f'（修改 {mod_n} 条、新增 {add_n} 条、删除 {rem_n} 条），'
        f'系统已按版本链归档新版并保留旧版原文，点击前往新版详情页查看条款对比。'
    )
    link_path = f'/policies/{new_policy_id}'

    notified = 0
    for tid in tenant_ids:
        users = (
            session.query(User.id)
            .filter(User.tenant_id == tid, User.is_active.is_(True))
            .all()
        )
        for (uid,) in users:
            if create_notification_safe(
                session,
                tenant_id=tid,
                recipient_user_id=int(uid),
                category='policy_change',
                title=notif_title,
                content=notif_content,
                related_type='policy',
                related_id=new_policy_id,
                link_path=link_path,
                dedupe_key=f'pol_upd:{tid}:{int(uid)}:{old_policy.policy_id}:{new_policy_id}',
            ):
                notified += 1
    return notified


def check_policy_official_update(
    session: Session,
    policy_id: str,
    *,
    actor: Optional[dict[str, Any]] = None,
    fetcher: Optional[Any] = None,
    resolver: Optional[Any] = None,
    http_client_factory: Optional[Any] = None,
) -> dict[str, Any]:
    """检测单篇政策官网原文是否发生变更，若变更则按只增不改原则创建新版并推送变更通知。"""
    clean_pid = (policy_id or '').strip()
    pol = session.get(Policy, clean_pid) if clean_pid else None
    if pol is None:
        raise EnterpriseServiceError(404, 'policy_not_found', '未找到指定的政策文件')

    pol_title = pol.title or pol.policy_id
    if pol.content_status != 'full_text':
        return {
            'policy_id': pol.policy_id,
            'title': pol_title,
            'status': 'skipped',
            'changed': False,
            'message': '该政策为仅外链记录，请先补齐正文后再检测官网更新',
            'last_verified_at': pol.last_verified_at.isoformat() if pol.last_verified_at else None,
            'new_policy_id': None,
            'existing_policy_id': None,
            'diff_summary': None,
            'notified_count': 0,
        }

    src_url = (pol.source_url or '').strip()
    if not src_url:
        return {
            'policy_id': pol.policy_id,
            'title': pol_title,
            'status': 'skipped',
            'changed': False,
            'message': '该政策未登记官方原文链接，已跳过检测',
            'last_verified_at': pol.last_verified_at.isoformat() if pol.last_verified_at else None,
            'new_policy_id': None,
            'existing_policy_id': None,
            'diff_summary': None,
            'notified_count': 0,
        }

    try:
        validated_url = validate_source_url(src_url)
    except SourceGuardError as exc:
        return {
            'policy_id': pol.policy_id,
            'title': pol_title,
            'status': 'skipped',
            'changed': False,
            'message': f'官方链接不在受控白名单内，已跳过检测：{exc.message}',
            'last_verified_at': pol.last_verified_at.isoformat() if pol.last_verified_at else None,
            'new_policy_id': None,
            'existing_policy_id': None,
            'diff_summary': None,
            'notified_count': 0,
        }

    try:
        if callable(fetcher):
            fetched = fetcher(validated_url)
        else:
            fetched = fetch_and_extract_policy(
                validated_url,
                resolver=resolver,
                http_client_factory=http_client_factory,
            )
    except Exception as exc:
        fetched = {
            'ok': False,
            'verification_status': 'unreachable',
            'verification_error': f'官网抓取异常：{type(exc).__name__}',
        }

    # 分支 A：抓取失败 / 反爬 / 超时 -> 安全降级，绝不误判或覆写旧版
    if not fetched or not fetched.get('ok'):
        err_msg = str((fetched or {}).get('verification_error') or '官网原文抓取失败，已安全保留现有版本')
        return {
            'policy_id': pol.policy_id,
            'title': pol_title,
            'status': 'fetch_failed',
            'changed': False,
            'message': err_msg,
            'last_verified_at': pol.last_verified_at.isoformat() if pol.last_verified_at else None,
            'new_policy_id': None,
            'existing_policy_id': None,
            'diff_summary': None,
            'notified_count': 0,
        }

    raw_bytes = bytes(fetched.get('raw_bytes') or b'')
    norm_ext = str(fetched.get('raw_ext') or '.html').strip().lower()
    if not norm_ext.startswith('.'):
        norm_ext = f'.{norm_ext}'
    new_text = str(fetched.get('extracted_text') or '')
    if not new_text and raw_bytes:
        try:
            new_text = extract_text_bj27(raw_bytes, norm_ext)
        except Exception as exc:
            return {
                'policy_id': pol.policy_id,
                'title': pol_title,
                'status': 'fetch_failed',
                'changed': False,
                'message': f'官网正文解析失败：{type(exc).__name__}',
                'last_verified_at': pol.last_verified_at.isoformat() if pol.last_verified_at else None,
                'new_policy_id': None,
                'existing_policy_id': None,
                'diff_summary': None,
                'notified_count': 0,
            }

    if len(new_text.strip()) < 20 or not raw_bytes:
        return {
            'policy_id': pol.policy_id,
            'title': pol_title,
            'status': 'fetch_failed',
            'changed': False,
            'message': '官网返回有效正文不足 20 字，已安全忽略本次检测',
            'last_verified_at': pol.last_verified_at.isoformat() if pol.last_verified_at else None,
            'new_policy_id': None,
            'existing_policy_id': None,
            'diff_summary': None,
            'notified_count': 0,
        }

    new_text_sha = sha256_text(new_text)
    new_file_sha = sha256_bytes(raw_bytes)
    old_text_sha = pol.raw_text_sha256 or (sha256_text(pol.raw_text) if pol.raw_text else None)
    now = datetime.now()

    # 分支 B：哈希一致 -> 更新 last_verified_at，无变更
    if old_text_sha and new_text_sha == old_text_sha:
        pol.last_verified_at = now
        session.add(AuditLog(
            user_name=str((actor or {}).get('sub') or 'admin'),
            role=str((actor or {}).get('role') or 'admin'),
            tenant_id=(actor or {}).get('tenant_id'),
            action='policy_update_checked',
            target=f'policy:{pol.policy_id}',
            detail=json.dumps({'status': 'unchanged', 'text_sha256': new_text_sha[:16]}, ensure_ascii=False),
            created_at=now,
        ))
        session.flush()
        return {
            'policy_id': pol.policy_id,
            'title': pol_title,
            'status': 'unchanged',
            'changed': False,
            'message': '官网正文核验一致，暂无更新',
            'last_verified_at': now.isoformat(),
            'new_policy_id': None,
            'existing_policy_id': None,
            'diff_summary': None,
            'notified_count': 0,
        }

    # 分支 D：库内已存在相同正文/文件哈希的新版 -> 幂等返回不重复建版
    existing_pol = (
        session.query(Policy)
        .filter(Policy.raw_text_sha256 == new_text_sha, Policy.policy_id != pol.policy_id)
        .first()
    )
    if existing_pol is None:
        existing_file = (
            session.query(PolicyFile)
            .filter(PolicyFile.sha256 == new_file_sha, PolicyFile.policy_id != pol.policy_id)
            .first()
        )
        if existing_file is not None:
            existing_pol = session.get(Policy, existing_file.policy_id)

    if existing_pol is not None:
        pol.last_verified_at = now
        session.add(AuditLog(
            user_name=str((actor or {}).get('sub') or 'admin'),
            role=str((actor or {}).get('role') or 'admin'),
            tenant_id=(actor or {}).get('tenant_id'),
            action='policy_update_checked',
            target=f'policy:{pol.policy_id}',
            detail=json.dumps({
                'status': 'already_recorded',
                'existing_policy_id': existing_pol.policy_id,
            }, ensure_ascii=False),
            created_at=now,
        ))
        session.flush()
        return {
            'policy_id': pol.policy_id,
            'title': pol_title,
            'status': 'already_recorded',
            'changed': False,
            'message': f'官网最新内容已收录为库内版本「{clean_policy_title(existing_pol.title)}」，无需重复创建新版',
            'last_verified_at': now.isoformat(),
            'new_policy_id': None,
            'existing_policy_id': existing_pol.policy_id,
            'diff_summary': None,
            'notified_count': 0,
        }

    # 分支 C：检测到真实正文变更 -> 严格只增不改创建新版 Policy 并形成版本链
    new_pid = f'POL-UPD-{now.strftime("%Y%m%d")}-{uuid4().hex[:8].upper()}'
    fid = f'F-{new_pid}-BODY'
    rel_key = f'manual/{now.strftime("%Y")}/{now.strftime("%m")}/{new_pid}{norm_ext}'
    root = _storage_root().resolve()
    target_path = (root / rel_key).resolve()
    if not target_path.is_relative_to(root):
        raise EnterpriseServiceError(422, 'unsafe_storage_key', '存储路径越界')
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_bytes(raw_bytes)

    meta = fetched.get('metadata') if isinstance(fetched.get('metadata'), dict) else {}
    raw_meta_title = clean_policy_title(str(meta.get('title') or ''))
    new_title = (
        raw_meta_title
        if raw_meta_title and raw_meta_title != '未命名官方政策' and len(raw_meta_title) >= 4
        else clean_policy_title(pol.title) or pol.title
    )
    new_issuer = str(meta.get('issuer') or '').strip() or pol.issuer
    new_doc_no = str(meta.get('document_no') or '').strip() or pol.document_no
    try:
        new_pub_at = parse_iso_date(meta.get('published_at'), 'published_at') or pol.published_at
    except Exception:
        new_pub_at = pol.published_at
    try:
        new_deadline = parse_iso_date(meta.get('deadline'), 'deadline') or pol.deadline
    except Exception:
        new_deadline = pol.deadline
    eff_source_url = str(fetched.get('final_url') or validated_url)

    try:
        new_pol = Policy(
            policy_id=new_pid,
            title=new_title,
            issuer=new_issuer,
            document_no=new_doc_no,
            policy_type=pol.policy_type,
            source_id=pol.source_id,
            source_url=eff_source_url,
            region_code=pol.region_code,
            region_name=pol.region_name,
            published_at=new_pub_at,
            effective_from=pol.effective_from,
            effective_to=pol.effective_to,
            deadline=new_deadline,
            status='active',
            review_status='manual_verified',
            origin='official_update',
            revision_of=pol.policy_id,
            supersedes=pol.policy_id,
            raw_text=new_text,
            raw_text_available=True,
            raw_text_sha256=new_text_sha,
            content_status='full_text',
            body_status_label=None,
            auto_interpretation_enabled=True,
            eligible_subjects=infer_eligible_subjects(new_title, new_issuer, new_text, pol.policy_type),
            last_verified_at=now,
            created_at=now,
            updated_at=now,
        )
        session.add(new_pol)
        session.flush()

        pfile = PolicyFile(
            file_id=fid,
            policy_id=new_pid,
            role='body',
            storage_key=rel_key,
            sha256=new_file_sha,
            extracted_sha256=new_file_sha,
            extracted_text=new_text,
            mime_type=_MIME_BY_EXT.get(norm_ext, 'application/octet-stream'),
            byte_size=len(raw_bytes),
            parse_status='parsed',
            origin='manual_import',
            source_url=eff_source_url,
            fetched_at=now,
        )
        session.add(pfile)
        session.flush()

        clauses = split_text_into_clauses(new_text)
        for cl in clauses:
            session.add(PolicyClause(
                clause_id=f'CL-{new_pid}-{cl["seq"]:04d}',
                policy_id=new_pid,
                file_id=fid,
                seq=cl['seq'],
                clause_no=cl['clause_no'],
                char_start=cl['char_start'],
                char_end=cl['char_end'],
                text=cl['text'],
                source_sha256=new_file_sha,
                origin='manual_import',
            ))

        old_inds = (
            session.query(PolicyIndustry)
            .filter(PolicyIndustry.policy_id == pol.policy_id)
            .all()
        )
        for pi in old_inds:
            session.add(PolicyIndustry(
                policy_id=new_pid,
                industry_code=pi.industry_code,
                industry_name=pi.industry_name,
            ))

        # 旧版仅标记状态 superseded 与核验时间，绝不篡改原文/条款/文件
        if (pol.status or 'active').strip() == 'active':
            pol.status = 'superseded'
        pol.last_verified_at = now
        pol.updated_at = now
        session.flush()

        diff_res = compute_clause_diff(session, new_pid, compare_to=pol.policy_id)
        diff_summary = dict(diff_res.get('summary') or {'unchanged': 0, 'modified': 0, 'added': 0, 'removed': 0, 'total': 0})

        notified_count = _notify_watchlist_tenants_policy_updated(
            session,
            old_policy=pol,
            new_policy_id=new_pid,
            diff_summary=diff_summary,
        )

        session.add(AuditLog(
            user_name=str((actor or {}).get('sub') or 'admin'),
            role=str((actor or {}).get('role') or 'admin'),
            tenant_id=(actor or {}).get('tenant_id'),
            action='policy_update_detected',
            target=f'policy:{pol.policy_id}',
            detail=json.dumps({
                'old_policy_id': pol.policy_id,
                'new_policy_id': new_pid,
                'diff_summary': diff_summary,
                'notified_count': notified_count,
            }, ensure_ascii=False),
            created_at=now,
        ))
        session.flush()
    except Exception:
        if target_path.exists():
            target_path.unlink(missing_ok=True)
        raise

    return {
        'policy_id': pol.policy_id,
        'title': pol_title,
        'status': 'updated',
        'changed': True,
        'message': (
            f'检测到官网正文更新，已创建新版并保留旧版原文'
            f'（修改 {diff_summary.get("modified", 0)} 条、新增 {diff_summary.get("added", 0)} 条、删除 {diff_summary.get("removed", 0)} 条）'
        ),
        'last_verified_at': now.isoformat(),
        'new_policy_id': new_pid,
        'existing_policy_id': None,
        'diff_summary': diff_summary,
        'notified_count': notified_count,
    }


def check_policies_official_updates_batch(
    session: Session,
    *,
    policy_ids: Optional[list[str]] = None,
    limit: int = 30,
    actor: Optional[dict[str, Any]] = None,
    fetcher: Optional[Any] = None,
    resolver: Optional[Any] = None,
    http_client_factory: Optional[Any] = None,
) -> dict[str, Any]:
    """批量检测官网政策更新（逐篇 SAVEPOINT 事务隔离）。"""
    max_n = max(1, min(100, int(limit or 30)))
    target_rows: list[Policy] = []

    if policy_ids:
        seen: set[str] = set()
        for raw_id in policy_ids:
            pid = str(raw_id or '').strip()
            if not pid or pid in seen:
                continue
            seen.add(pid)
            pol = session.get(Policy, pid)
            if pol is not None:
                target_rows.append(pol)
            if len(target_rows) >= max_n:
                break
    else:
        rows = (
            session.query(Policy)
            .filter(
                Policy.status == 'active',
                Policy.content_status == 'full_text',
                Policy.source_url.isnot(None),
            )
            .all()
        )
        rows.sort(key=lambda p: (0 if p.last_verified_at is None else 1, p.last_verified_at or datetime.min, p.policy_id))
        for pol in rows:
            if (pol.source_url or '').strip():
                target_rows.append(pol)
                if len(target_rows) >= max_n:
                    break

    items: list[dict[str, Any]] = []
    counts = {
        'updated': 0,
        'unchanged': 0,
        'already_recorded': 0,
        'skipped': 0,
        'failed': 0,
    }

    for pol in target_rows:
        pid = pol.policy_id
        title = pol.title or pid
        try:
            with session.begin_nested():
                res = check_policy_official_update(
                    session,
                    pid,
                    actor=actor,
                    fetcher=fetcher,
                    resolver=resolver,
                    http_client_factory=http_client_factory,
                )
            st = str(res['status'])
            if st == 'updated':
                counts['updated'] += 1
            elif st == 'unchanged':
                counts['unchanged'] += 1
            elif st == 'already_recorded':
                counts['already_recorded'] += 1
            elif st == 'skipped':
                counts['skipped'] += 1
            else:
                counts['failed'] += 1
            items.append(res)
        except Exception as exc:
            counts['failed'] += 1
            items.append({
                'policy_id': pid,
                'title': title,
                'status': 'fetch_failed',
                'changed': False,
                'message': f'检测异常：{type(exc).__name__}',
                'last_verified_at': pol.last_verified_at.isoformat() if pol.last_verified_at else None,
                'new_policy_id': None,
                'existing_policy_id': None,
                'diff_summary': None,
                'notified_count': 0,
            })

    return {
        'checked': len(target_rows),
        'updated': counts['updated'],
        'unchanged': counts['unchanged'],
        'already_recorded': counts['already_recorded'],
        'skipped': counts['skipped'],
        'failed': counts['failed'],
        'items': items,
    }
