# -*- coding: utf-8 -*-
"""C6 · 可溯源政策问答服务（F7，五类分流 + 三道 0-Token 前置拦截 + 内网模型 + 逐字引用校验）。

铁律：
1. 资格裁决/承诺类问题 0-Token 确定性拒答（绝不调模型），引导至自评清单；
2. link_only 政策由 policy_guard.assert_auto_interpretable() 拦截返回 409；
3. 无原文证据 / 无关联新旧版本 / 缺少画像对照上下文 -> 0-Token 确定性拒答；
4. 有证据后必须经 privacy_sanitizer 脱敏 + inner 模型（无 Key 报 503）；
5. 回答必须过 core.citation_gate.validate_qa_citations()；硬错误或 fact_not_found 整条转拒答；
6. qa_records 只追加不覆盖，返回字典严禁包含 model_env / model_name。
"""
from __future__ import annotations

from datetime import datetime
import json
import os
import re
import threading
import time
from typing import Any, Iterator, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from backend.models import (
    AuditLog,
    Enterprise,
    EnterpriseProfile,
    Policy,
    PolicyClause,
    PolicyFile,
    PolicyMatch,
    QaRecord,
)
from backend.services.enterprise import EnterpriseServiceError
from backend.services.llm_usage import attach_llm_usage_hook, record_usage_fallback
from backend.services.interpretation import (
    _extract_json_object,
    _policy_version_for,
    _resolve_target_profile,
)
from backend.services.policy_guard import (
    PolicyNotInterpretableError,
    assert_auto_interpretable,
)
from core.citation_gate import validate_qa_citations
from core.llm_gateway import get_llm_client
from core.policy_retriever import ClauseCandidate, RetrievedEvidence, retrieve_policy_clauses
from core.privacy_sanitizer import sanitize_chat_messages

QA_DISCLAIMER = '本回答仅基于政策库原文片段生成，不构成申报资格认定，不承诺申报通过，不替代官方审核。'

_QUALIFICATION_BLOCK_RE = re.compile(
    r'(?:'
    r'能不能过|能通过吗|能否通过|能过审吗|能否过审|过得了吗|能申请成功吗|能不能申报成功|'
    r'符合.{0,10}(?:申报)?资格|够不够格|有没有资格|算不算符合|是不是符合|能不能申报|'
    r'包过|稳过|必过|一定能批|保证通过|确保通过|肯定能过|通过率|获批概率|能批多少钱|能拿多少钱|'
    r'能拿多少补贴|能拿多少资助|能申请多少|'
    r'帮我认定|替我认定|资格认定结论|能评上吗|评得上吗|是否满足全部条件|能否获批|'
    r'双湃智安符合.{0,12}吗|我司符合.{0,12}吗|我们符合.{0,12}吗'
    r')'
)

_VERSION_CMP_RE = re.compile(r'版本|旧版|新版|修订|废止|替代|新旧|对比|对照|之前和现在|变化')
_PROFILE_REL_RE = re.compile(r'我司|我们公司|本企业|这家企业|双湃|地区和行业|跟我|和我|对我司|与我|画像|对应关系|面向.{0,8}行业')
_NEXT_ACTION_RE = re.compile(r'下一步|怎么申报|如何申报|准备什么材料|材料清单|申报流程|办理步骤|如何办理|怎么准备|提交什么|去哪申报')
_UNDERSTANDING_RE = re.compile(r'什么意思|怎么理解|如何理解|解读|含义|解释|适用对象|口径|为什么|指什么|定义')

_QUALIFICATION_REFUSAL_TEXT = (
    '本助手仅提供基于政策原文的预检与条款对照服务，不做申报资格认定、不预测审批结果、不承诺申报通过或获批金额。'
    '建议前往对应政策的「适用条件自评」清单逐条勾选核对，并参考「五段式预检解读」与官方最新通知自行判断。'
)
_NO_EVIDENCE_REFUSAL_TEXT = (
    '当前政策库可用原文条款中未检索到与该问题直接对应的依据，无法作答。'
    '为避免无依据猜测，请尝试换用更具体的政策名称、文号、条款关键词，或直接查阅官方门户。'
)
_NO_VERSION_REFUSAL_TEXT = (
    '库内当前暂无该政策关联的新旧版本对照原文记录，无法执行版本差异比对。'
    '建议核对官方门户发布的修订通知与废止说明。'
)
_PROFILE_REQUIRED_REFUSAL_TEXT = (
    '回答“与企业地区和行业的关系”需要已确认的激活企业画像。'
    '请先前往「企业画像」页创建、激活并确认企业信息后再提问。'
)
_CITATION_FAILED_REFUSAL_TEXT = (
    '生成的草稿未通过原文逐字引用或事实出处校验，已按合规要求拦截并拒答。'
    '请直接参阅政策原文条款或缩小提问范围后重试。'
)

_QUESTION_TYPE_LABELS: dict[str, str] = {
    'qualification_blocked': '资格裁决拦截',
    'policy_fact': '政策事实',
    'policy_understanding': '政策理解',
    'version_comparison': '新旧版本比较',
    'profile_relation': '与地区和行业的关系',
    'next_action': '下一步动作',
}
_CITATIONS_DELIMITER = '---CITATIONS_JSON---'


class _StreamDelimiterFilter:
    """滑动尾缓冲状态机：避免 ---CITATIONS_JSON--- 被拆成两块时向前端漏出残片。"""

    def __init__(self, delimiter: str = _CITATIONS_DELIMITER) -> None:
        self._delimiter = delimiter
        self._keep_len = len(delimiter) - 1
        self._buf = ''
        self._in_citations = False
        self._json_mode: Optional[bool] = None
        self.full_raw = ''

    def feed(self, piece: str) -> str:
        if not piece:
            return ''
        self.full_raw += piece
        if self._in_citations:
            return ''

        self._buf += piece
        if self._json_mode is None:
            stripped = self._buf.lstrip()
            if not stripped:
                return ''
            if stripped.startswith('{') or stripped.startswith('```'):
                self._json_mode = True
                return ''
            if len(stripped) < 3 and ('{'.startswith(stripped) or '```'.startswith(stripped)):
                return ''
            self._json_mode = False

        if self._json_mode:
            return ''

        idx = self._buf.find(self._delimiter)
        if idx >= 0:
            emit = self._buf[:idx].rstrip('\r\n')
            self._buf = ''
            self._in_citations = True
            return emit

        if len(self._buf) <= self._keep_len:
            return ''
        safe_end = len(self._buf) - self._keep_len
        emit = self._buf[:safe_end]
        self._buf = self._buf[safe_end:]
        return emit


def _parse_stream_output(raw_text: str) -> tuple[str, Any]:
    text = (raw_text or '').strip()
    if not text:
        raise ValueError('empty_llm_output')
    if _CITATIONS_DELIMITER in text:
        body_part, cite_part = text.split(_CITATIONS_DELIMITER, 1)
        answer = body_part.strip()
        if not answer:
            raise ValueError('empty_answer_body')
        cite_obj = _extract_json_object(cite_part)
        return answer, cite_obj.get('citations')
    draft_obj = _extract_json_object(text)
    answer = str(draft_obj.get('answer') or '').strip()
    if not answer:
        raise ValueError('empty_answer_body')
    return answer, draft_obj.get('citations')


def _load_qa_history(
    session: Session,
    tenant_id: int,
    policy_id: Optional[str],
    history_turns: int,
) -> list[tuple[str, str]]:
    """仅读取同租户、同政策（或全库综合 IS NULL）且未被拒答的最近 N 轮历史问答。"""
    turns = max(0, min(5, int(history_turns or 0)))
    if turns <= 0:
        return []
    query = session.query(QaRecord.question, QaRecord.answer).filter(
        QaRecord.tenant_id == int(tenant_id),
        QaRecord.refused.is_(False),
    )
    if policy_id is not None:
        query = query.filter(QaRecord.policy_id == policy_id)
    else:
        query = query.filter(QaRecord.policy_id.is_(None))
    rows = query.order_by(QaRecord.id.desc()).limit(turns).all()
    rows.reverse()
    out: list[tuple[str, str]] = []
    for q_txt, a_txt in rows:
        q_clean = str(q_txt or '').strip()
        a_clean = str(a_txt or '').strip()
        if q_clean and a_clean:
            out.append((q_clean[:400], a_clean[:800]))
    return out


def _resolve_qa_llm_client(llm_client: Any = None) -> tuple[Any, Optional[str], Optional[str]]:
    if llm_client is not None:
        return llm_client, 'test_mock', 'mock_client'
    try:
        client = get_llm_client()
        model_env = os.environ.get('MODEL_ENV', 'prod').strip() or 'prod'
        models_dict = getattr(client, 'models', None)
        model_name = (
            str(models_dict.get('flagship') or models_dict.get('flash') or '')
            if isinstance(models_dict, dict)
            else None
        )
        return client, model_env, model_name
    except RuntimeError as exc:
        msg = str(exc)
        if 'STRICT_INNER_MODEL_ONLY' in msg:
            raise EnterpriseServiceError(503, 'strict_inner_policy_blocked', msg) from exc
        raise EnterpriseServiceError(
            503, 'llm_not_configured',
            '内网模型服务未配置（缺少 PRIVATE_API_KEY），无法生成问答回复。请配置后再试。',
        ) from exc
    except ValueError as exc:
        raise EnterpriseServiceError(503, 'llm_not_configured', str(exc)) from exc


def classify_question(question: str) -> str:
    """确定性五类分流 + 资格裁决/承诺类拦截（0-Token）。"""
    q = (question or '').strip()
    if not q:
        return 'policy_fact'
    if _QUALIFICATION_BLOCK_RE.search(q):
        return 'qualification_blocked'
    if _VERSION_CMP_RE.search(q):
        return 'version_comparison'
    if _PROFILE_REL_RE.search(q):
        return 'profile_relation'
    if _NEXT_ACTION_RE.search(q):
        return 'next_action'
    if _UNDERSTANDING_RE.search(q):
        return 'policy_understanding'
    return 'policy_fact'


def list_qa_policies(session: Session) -> list[dict[str, Any]]:
    """极轻量下拉列表：仅返回可供追问的 full_text 政策简要信息。"""
    rows = (
        session.query(Policy.policy_id, Policy.title, Policy.status, Policy.region_name)
        .filter(
            Policy.content_status == 'full_text',
            Policy.auto_interpretation_enabled.is_(True),
        )
        .order_by(Policy.region_code.asc(), Policy.policy_id.asc())
        .all()
    )
    return [
        {
            'policy_id': r[0],
            'title': r[1],
            'status': (r[2] or 'active').strip() or 'active',
            'region_name': r[3],
        }
        for r in rows
    ]


def _serialize_qa_record(record: QaRecord, policy_title: Optional[str] = None) -> dict[str, Any]:
    """序列化 QaRecord（严禁暴露 model_env / model_name）。"""
    facts = record.facts if isinstance(record.facts, list) else []
    has_uncertain = any(
        isinstance(f, dict) and not bool(f.get('semantic_verified', False)) and bool(f.get('literal_found', False))
        for f in facts
    ) and not bool(record.refused)
    return {
        'id': int(record.id),
        'policy_id': record.policy_id,
        'policy_title': policy_title,
        'enterprise_id': record.enterprise_id,
        'question': record.question,
        'question_type': record.question_type,
        'answer': record.answer,
        'refused': bool(record.refused),
        'refusal_reason': record.refusal_reason,
        'has_uncertain_semantics': has_uncertain,
        'citations': list(record.citations or []),
        'facts': facts,
        'policy_version': record.policy_version,
        'latency_ms': record.latency_ms,
        'created_at': record.created_at.isoformat() if record.created_at else None,
        'disclaimer': QA_DISCLAIMER,
    }


def _persist_qa(
    session: Session,
    *,
    tenant_id: int,
    enterprise_id: Optional[int],
    policy_id: Optional[str],
    policy_title: Optional[str],
    question: str,
    question_type: str,
    answer: str,
    refused: bool,
    refusal_reason: Optional[str],
    citations: list[dict[str, Any]],
    facts: list[dict[str, Any]],
    policy_version: Optional[str],
    model_env: Optional[str],
    model_name: Optional[str],
    actor: Optional[dict[str, Any]],
    latency_ms: int,
    has_uncertain_semantics: bool = False,
) -> dict[str, Any]:
    record = QaRecord(
        tenant_id=int(tenant_id),
        enterprise_id=enterprise_id,
        policy_id=policy_id,
        question=question,
        question_type=question_type,
        answer=answer,
        refused=bool(refused),
        refusal_reason=refusal_reason,
        policy_version=policy_version,
        citations=citations,
        facts=facts,
        model_env=model_env,
        model_name=model_name,
        created_by=str((actor or {}).get('sub') or 'user'),
        latency_ms=int(latency_ms),
        created_at=datetime.now(),
    )
    session.add(record)
    session.flush()
    out = _serialize_qa_record(record, policy_title=policy_title)
    out['has_uncertain_semantics'] = bool(has_uncertain_semantics) and not bool(refused)
    return out


def _collect_candidates_for_policies(
    session: Session,
    policy_ids: list[str],
) -> tuple[list[ClauseCandidate], dict[str, Policy]]:
    """批量加载目标 full_text 政策的可用条款候选（严格过滤 link_only）。"""
    if not policy_ids:
        return [], {}
    policies = (
        session.query(Policy)
        .filter(
            Policy.policy_id.in_(policy_ids),
            Policy.content_status == 'full_text',
            Policy.auto_interpretation_enabled.is_(True),
        )
        .all()
    )
    pol_map = {p.policy_id: p for p in policies}
    if not pol_map:
        return [], {}

    allowed_ids = list(pol_map.keys())
    file_urls = {
        r[0]: r[1]
        for r in session.query(PolicyFile.file_id, PolicyFile.source_url)
        .filter(PolicyFile.policy_id.in_(allowed_ids))
        .all()
    }
    clauses = (
        session.query(PolicyClause)
        .filter(PolicyClause.policy_id.in_(allowed_ids))
        .order_by(PolicyClause.policy_id.asc(), PolicyClause.seq.asc())
        .all()
    )
    candidates: list[ClauseCandidate] = []
    for cl in clauses:
        pol = pol_map.get(cl.policy_id)
        if pol is None:
            continue
        candidates.append(ClauseCandidate(
            clause_id=cl.clause_id,
            policy_id=pol.policy_id,
            policy_title=pol.title,
            policy_status=(pol.status or 'active').strip() or 'active',
            document_no=pol.document_no or '',
            clause_no=cl.clause_no or f'原文段 {cl.seq}',
            seq=int(cl.seq),
            char_start=int(cl.char_start),
            char_end=int(cl.char_end),
            text=cl.text,
            source_url=file_urls.get(cl.file_id) or pol.source_url,
            page_no=cl.page_no,
        ))
    return candidates, pol_map


def _find_related_version_policies(session: Session, policy: Policy) -> list[str]:
    """查找通过 revision_of / supersedes 关联的新旧版本政策 ID（不含自身）。"""
    clauses_cond = [
        Policy.revision_of == policy.policy_id,
        Policy.supersedes == policy.policy_id,
    ]
    if policy.revision_of:
        clauses_cond.append(Policy.policy_id == policy.revision_of)
    if policy.supersedes:
        clauses_cond.append(Policy.policy_id == policy.supersedes)
    rows = (
        session.query(Policy.policy_id)
        .filter(
            Policy.policy_id != policy.policy_id,
            Policy.content_status == 'full_text',
            Policy.auto_interpretation_enabled.is_(True),
            or_(*clauses_cond),
        )
        .all()
    )
    return [r[0] for r in rows]


def _build_qa_messages(
    question: str,
    question_type: str,
    evidence: list[RetrievedEvidence],
    pol_map: dict[str, Policy],
    prof: Optional[EnterpriseProfile],
    history: Optional[list[tuple[str, str]]] = None,
) -> list[dict[str, str]]:
    non_active_statuses = sorted({
        (pol.status or '').strip()
        for pol in pol_map.values()
        if (pol.status or '').strip() not in ('', 'active')
    })
    status_hint = ''
    if non_active_statuses:
        markers = '、'.join(f'[状态:{st}]' for st in non_active_statuses)
        status_hint = f'\n重要：所引证据涉及非现行政策，回答 answer 中必须包含对应字面标记 {markers}。'

    ev_lines: list[str] = []
    for ev in evidence:
        c = ev.candidate
        ev_lines.append(
            f'policy_id={c.policy_id} | title={c.policy_title} | status={c.policy_status} | '
            f'clause_id={c.clause_id} | clause_no={c.clause_no} | '
            f'char_start={c.char_start} | char_end={c.char_end}\n{c.text}'
        )

    prof_ctx = '无（单政策客观提问）'
    if prof is not None:
        prof_ctx = (
            f'地区编码={prof.region_code}；行业编码={prof.industry_code}；规模={prof.scale or "未知"}；'
            f'已有资质={",".join(prof.qualifications or []) or "无"}；关键词={",".join(prof.keywords or []) or "无"}'
        )

    system_msg = (
        '你是企业政策资质预审智能体的可溯源问答助手。请严格仅依据提供的政策原文证据回答，'
        '绝不编造条款、数字、日期或文号，绝不下“符合/不符合申报资格”结论或承诺通过。'
        '必须输出合法 JSON 对象：{"answer": "中文回答", "citations": [{"clause_id": "...", '
        '"char_start": 整数, "char_end": 整数, "quote": "逐字原文切片"}]}。'
        '硬规则：1. citations 非空，quote 必须逐字等于对应条款切片且偏移位于条款范围内；'
        '2. answer 中的任何日期/金额/文号必须原样出现在所引 quote 或对应政策元数据中。'
        + status_hint
    )
    user_msg = (
        f'问题类型：{_QUESTION_TYPE_LABELS.get(question_type, question_type)}\n'
        f'企业画像参考：{prof_ctx}\n'
        f'用户问题：{question}\n\n'
        f'检索到的原文证据：\n' + '\n---\n'.join(ev_lines)
    )
    msgs: list[dict[str, str]] = [{'role': 'system', 'content': system_msg}]
    for prev_q, prev_a in (history or []):
        msgs.append({'role': 'user', 'content': prev_q})
        msgs.append({'role': 'assistant', 'content': prev_a})
    msgs.append({'role': 'user', 'content': user_msg})
    return msgs


def _build_qa_stream_messages(
    question: str,
    question_type: str,
    evidence: list[RetrievedEvidence],
    pol_map: dict[str, Policy],
    prof: Optional[EnterpriseProfile],
    history: Optional[list[tuple[str, str]]] = None,
) -> list[dict[str, str]]:
    """流式专用提示词：先直出中文正文，结尾另起一行输出分隔符与 citations JSON。"""
    non_active_statuses = sorted({
        (pol.status or '').strip()
        for pol in pol_map.values()
        if (pol.status or '').strip() not in ('', 'active')
    })
    status_hint = ''
    if non_active_statuses:
        markers = '、'.join(f'[状态:{st}]' for st in non_active_statuses)
        status_hint = f'\n重要：所引证据涉及非现行政策，回答正文中必须包含对应字面标记 {markers}。'

    ev_lines: list[str] = []
    for ev in evidence:
        c = ev.candidate
        ev_lines.append(
            f'policy_id={c.policy_id} | title={c.policy_title} | status={c.policy_status} | '
            f'clause_id={c.clause_id} | clause_no={c.clause_no} | '
            f'char_start={c.char_start} | char_end={c.char_end}\n{c.text}'
        )

    prof_ctx = '无（单政策客观提问）'
    if prof is not None:
        prof_ctx = (
            f'地区编码={prof.region_code}；行业编码={prof.industry_code}；规模={prof.scale or "未知"}；'
            f'已有资质={",".join(prof.qualifications or []) or "无"}；关键词={",".join(prof.keywords or []) or "无"}'
        )

    system_msg = (
        '你是企业政策资质预审智能体的可溯源问答助手。请严格仅依据提供的政策原文证据回答，'
        '绝不编造条款、数字、日期或文号，绝不下“符合/不符合申报资格”结论或承诺通过。'
        '输出格式要求（严格遵守）：\n'
        '1. 先直接输出流畅的中文回答正文（不要用 JSON 包裹正文，不要输出 Markdown 代码围栏）；\n'
        f'2. 正文结束后另起一行输出固定分隔符 {_CITATIONS_DELIMITER}\n'
        '3. 分隔符下一行仅输出合法 JSON：{"citations": [{"clause_id": "...", "char_start": 整数, "char_end": 整数, "quote": "逐字原文切片"}]}\n'
        '硬规则：citations 必须非空，quote 逐字等于对应条款切片且偏移位于条款范围内；'
        '正文中的任何日期/金额/文号必须原样出现在所引 quote 或对应政策元数据中。'
        + status_hint
    )
    user_msg = (
        f'问题类型：{_QUESTION_TYPE_LABELS.get(question_type, question_type)}\n'
        f'企业画像参考：{prof_ctx}\n'
        f'用户问题：{question}\n\n'
        f'检索到的原文证据：\n' + '\n---\n'.join(ev_lines)
    )
    msgs: list[dict[str, str]] = [{'role': 'system', 'content': system_msg}]
    for prev_q, prev_a in (history or []):
        msgs.append({'role': 'user', 'content': prev_q})
        msgs.append({'role': 'assistant', 'content': prev_a})
    msgs.append({'role': 'user', 'content': user_msg})
    return msgs


def _prepare_qa_context(
    session: Session,
    tenant_id: int,
    question: str,
    *,
    policy_id: Optional[str] = None,
    profile_id: Optional[int] = None,
    actor: Optional[dict[str, Any]] = None,
    embedding_client: Any = None,
) -> dict[str, Any]:
    """共享前置检查、三道 0-Token 拦截与原文证据检索（供 sync 与 stream 复用）。"""
    clean_q = (question or '').strip()
    if not clean_q:
        raise EnterpriseServiceError(422, 'invalid_question', '问题内容不能为空')

    tid = int(tenant_id)
    clean_pid = policy_id.strip() if isinstance(policy_id, str) and policy_id.strip() else None
    q_type = classify_question(clean_q)

    target_policy: Optional[Policy] = None
    policy_version: Optional[str] = None
    if clean_pid is not None:
        target_policy = session.get(Policy, clean_pid)
        if target_policy is None:
            raise EnterpriseServiceError(404, 'policy_not_found', '政策不存在')
        try:
            assert_auto_interpretable(target_policy)
        except PolicyNotInterpretableError as exc:
            raise EnterpriseServiceError(409, 'policy_not_interpretable', str(exc)) from exc
        policy_version = _policy_version_for(session, target_policy)

    ent: Optional[Enterprise] = None
    prof: Optional[EnterpriseProfile] = None
    if profile_id is not None:
        ent, prof = _resolve_target_profile(session, tid, profile_id, require_confirmed=True)
    elif clean_pid is None:
        ent, prof = _resolve_target_profile(session, tid, None, require_confirmed=True)
    else:
        try:
            ent, prof = _resolve_target_profile(session, tid, None, require_confirmed=True)
        except EnterpriseServiceError:
            ent, prof = None, None

    base_ctx: dict[str, Any] = {
        'tid': tid,
        'clean_q': clean_q,
        'clean_pid': clean_pid,
        'q_type': q_type,
        'target_policy': target_policy,
        'policy_title': target_policy.title if target_policy is not None else None,
        'policy_version': policy_version,
        'ent': ent,
        'prof': prof,
        'scope_policy_ids': [],
        'evidence': [],
        'pol_map': {},
        'refusal': None,
    }

    # ── 拦截 ① · 资格裁决/承诺类问题（0-Token）──
    if q_type == 'qualification_blocked':
        base_ctx['refusal'] = (_QUALIFICATION_REFUSAL_TEXT, 'qualification_judgment_forbidden')
        return base_ctx

    # profile_relation 必须有已确认激活画像（0-Token）
    if q_type == 'profile_relation' and prof is None:
        base_ctx['refusal'] = (_PROFILE_REQUIRED_REFUSAL_TEXT, 'profile_required_for_relation')
        return base_ctx

    scope_policy_ids: list[str] = []
    if target_policy is not None:
        scope_policy_ids = [target_policy.policy_id]
        if q_type == 'version_comparison':
            related_ids = _find_related_version_policies(session, target_policy)
            if not related_ids:
                base_ctx['refusal'] = (_NO_VERSION_REFUSAL_TEXT, 'no_comparable_version')
                return base_ctx
            scope_policy_ids.extend(related_ids)
    else:
        assert ent is not None
        snap_ids = [
            r[0]
            for r in session.query(PolicyMatch.policy_id)
            .filter(PolicyMatch.tenant_id == tid, PolicyMatch.enterprise_id == ent.id)
            .all()
        ]
        if snap_ids:
            scope_policy_ids = snap_ids
        else:
            scope_policy_ids = [
                r[0]
                for r in session.query(Policy.policy_id)
                .filter(Policy.content_status == 'full_text', Policy.auto_interpretation_enabled.is_(True))
                .all()
            ]
        if q_type == 'version_comparison':
            linked = (
                session.query(Policy.policy_id)
                .filter(
                    Policy.policy_id.in_(scope_policy_ids),
                    Policy.content_status == 'full_text',
                    or_(Policy.revision_of.isnot(None), Policy.supersedes.isnot(None)),
                )
                .all()
            )
            if not linked:
                base_ctx['refusal'] = (_NO_VERSION_REFUSAL_TEXT, 'no_comparable_version')
                return base_ctx

    candidates, pol_map = _collect_candidates_for_policies(session, scope_policy_ids)
    emb_hook_attached = attach_llm_usage_hook(
        embedding_client,
        session,
        tenant_id=tid,
        user_id=(actor or {}).get('uid'),
        module='qa',
        target_id=clean_pid or 'multi_policy',
    )
    try:
        evidence = retrieve_policy_clauses(
            clean_q,
            candidates,
            top_k=8,
            embedding_client=embedding_client,
        )
    finally:
        if emb_hook_attached and callable(getattr(embedding_client, 'set_usage_hook', None)):
            try:
                embedding_client.set_usage_hook(None)
            except Exception:
                pass

    base_ctx['scope_policy_ids'] = scope_policy_ids
    base_ctx['pol_map'] = pol_map
    base_ctx['evidence'] = evidence
    if not evidence:
        base_ctx['refusal'] = (_NO_EVIDENCE_REFUSAL_TEXT, 'no_evidence_found')
    return base_ctx


def validate_qa_stream_request(
    session: Session,
    tenant_id: int,
    question: str,
    *,
    policy_id: Optional[str] = None,
    profile_id: Optional[int] = None,
    actor: Optional[dict[str, Any]] = None,
    llm_client: Any = None,
) -> None:
    """SSE 开流前校验（使 422/404/409/503 返回真实 HTTP 状态码，0-Token 拒答放行进流）。"""
    ctx = _prepare_qa_context(
        session,
        tenant_id,
        question,
        policy_id=policy_id,
        profile_id=profile_id,
        actor=actor,
    )
    if ctx['refusal'] is None:
        _resolve_qa_llm_client(llm_client)


def ask_policy_qa(
    session: Session,
    tenant_id: int,
    question: str,
    *,
    policy_id: Optional[str] = None,
    profile_id: Optional[int] = None,
    history_turns: int = 0,
    actor: Optional[dict[str, Any]] = None,
    llm_client: Any = None,
    embedding_client: Any = None,
) -> dict[str, Any]:
    """执行五类分流 + 三道前置拦截 + 脱敏 inner 模型调用 + citation_gate 严格校验与留痕。"""
    t0 = time.perf_counter()
    ctx = _prepare_qa_context(
        session,
        tenant_id,
        question,
        policy_id=policy_id,
        profile_id=profile_id,
        actor=actor,
        embedding_client=embedding_client,
    )
    tid = ctx['tid']
    clean_q = ctx['clean_q']
    clean_pid = ctx['clean_pid']
    q_type = ctx['q_type']
    policy_title = ctx['policy_title']
    policy_version = ctx['policy_version']
    ent = ctx['ent']
    prof = ctx['prof']
    scope_policy_ids = ctx['scope_policy_ids']
    pol_map = ctx['pol_map']
    evidence = ctx['evidence']

    if ctx['refusal'] is not None:
        refusal_text, refusal_reason = ctx['refusal']
        return _persist_qa(
            session,
            tenant_id=tid,
            enterprise_id=ent.id if ent is not None else None,
            policy_id=clean_pid,
            policy_title=policy_title,
            question=clean_q,
            question_type=q_type,
            answer=refusal_text,
            refused=True,
            refusal_reason=refusal_reason,
            citations=[],
            facts=[],
            policy_version=policy_version,
            model_env=None,
            model_name=None,
            actor=actor,
            latency_ms=int(round((time.perf_counter() - t0) * 1000)),
        )

    client, model_env, model_name = _resolve_qa_llm_client(llm_client)
    history = _load_qa_history(session, tid, clean_pid, history_turns)
    ev_pol_map = {ev.candidate.policy_id: pol_map[ev.candidate.policy_id] for ev in evidence if ev.candidate.policy_id in pol_map}
    messages = _build_qa_messages(clean_q, q_type, evidence, ev_pol_map, prof, history=history)
    sanitized_messages, _stats = sanitize_chat_messages(messages)

    hook_attached = attach_llm_usage_hook(
        client,
        session,
        tenant_id=tid,
        user_id=(actor or {}).get('uid'),
        module='qa',
        target_id=clean_pid or 'multi_policy',
    )
    try:
        llm_resp = client.chat(
            sanitized_messages,
            model_tier='flagship',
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

    if not hook_attached:
        record_usage_fallback(
            session,
            llm_resp,
            tenant_id=tid,
            user_id=(actor or {}).get('uid'),
            module='qa',
            target_id=clean_pid or 'multi_policy',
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

    try:
        draft_obj = _extract_json_object(str(raw_content))
    except Exception:
        session.add(AuditLog(
            user_name=str((actor or {}).get('sub') or 'user'),
            role=str((actor or {}).get('role') or 'user'),
            tenant_id=tid,
            action='qa_citation_rejected',
            target=clean_pid or 'multi_policy',
            detail=json.dumps({'reason': 'invalid_json'}, ensure_ascii=False),
            created_at=datetime.now(),
        ))
        return _persist_qa(
            session,
            tenant_id=tid,
            enterprise_id=ent.id if ent is not None else None,
            policy_id=clean_pid,
            policy_title=policy_title,
            question=clean_q,
            question_type=q_type,
            answer=_CITATION_FAILED_REFUSAL_TEXT,
            refused=True,
            refusal_reason='citation_verification_failed',
            citations=[],
            facts=[],
            policy_version=policy_version,
            model_env=model_env,
            model_name=model_name,
            actor=actor,
            latency_ms=int(round((time.perf_counter() - t0) * 1000)),
        )

    # ── 复用 core/citation_gate.validate_qa_citations 严格校验 ──
    gate_payload: dict[str, Any] = {
        'policy_id': clean_pid,
        'answer': draft_obj.get('answer'),
        'citations': draft_obj.get('citations'),
    }
    if clean_pid and q_type == 'version_comparison':
        gate_payload['allowed_policy_ids'] = list(scope_policy_ids)
    gate = validate_qa_citations(session, tid, gate_payload)
    if not gate['accepted']:
        session.add(AuditLog(
            user_name=str((actor or {}).get('sub') or 'user'),
            role=str((actor or {}).get('role') or 'user'),
            tenant_id=tid,
            action='qa_citation_rejected',
            target=clean_pid or 'multi_policy',
            detail=json.dumps({'errors': [e.get('code') for e in gate['hard_errors']]}, ensure_ascii=False),
            created_at=datetime.now(),
        ))
        return _persist_qa(
            session,
            tenant_id=tid,
            enterprise_id=ent.id if ent is not None else None,
            policy_id=clean_pid,
            policy_title=policy_title,
            question=clean_q,
            question_type=q_type,
            answer=_CITATION_FAILED_REFUSAL_TEXT,
            refused=True,
            refusal_reason='citation_verification_failed',
            citations=[],
            facts=gate['facts'],
            policy_version=policy_version,
            model_env=model_env,
            model_name=model_name,
            actor=actor,
            latency_ms=int(round((time.perf_counter() - t0) * 1000)),
        )

    return _persist_qa(
        session,
        tenant_id=tid,
        enterprise_id=ent.id if ent is not None else None,
        policy_id=clean_pid,
        policy_title=policy_title,
        question=clean_q,
        question_type=q_type,
        answer=str(draft_obj.get('answer') or '').strip(),
        refused=False,
        refusal_reason=None,
        citations=gate['citations'],
        facts=gate['facts'],
        policy_version=policy_version,
        model_env=model_env,
        model_name=model_name,
        actor=actor,
        latency_ms=int(round((time.perf_counter() - t0) * 1000)),
        has_uncertain_semantics=bool(gate['has_uncertain_semantics']),
    )


def ask_policy_qa_stream(
    session: Session,
    tenant_id: int,
    question: str,
    *,
    policy_id: Optional[str] = None,
    profile_id: Optional[int] = None,
    history_turns: int = 3,
    actor: Optional[dict[str, Any]] = None,
    llm_client: Any = None,
    embedding_client: Any = None,
    cancel_event: Optional[threading.Event] = None,
) -> Iterator[dict[str, Any]]:
    """C9.7b · 按政策分会话流式多轮问答（尾缓冲分隔符 + 断连不落库 + 引用闸门覆盖拦截）。"""
    t0 = time.perf_counter()
    ctx = _prepare_qa_context(
        session,
        tenant_id,
        question,
        policy_id=policy_id,
        profile_id=profile_id,
        actor=actor,
        embedding_client=embedding_client,
    )
    tid = ctx['tid']
    clean_q = ctx['clean_q']
    clean_pid = ctx['clean_pid']
    q_type = ctx['q_type']
    policy_title = ctx['policy_title']
    policy_version = ctx['policy_version']
    ent = ctx['ent']
    prof = ctx['prof']
    scope_policy_ids = ctx['scope_policy_ids']
    pol_map = ctx['pol_map']
    evidence = ctx['evidence']

    # ── 三道 0-Token 前置拦截：不调模型、不写用量日志 ──
    if ctx['refusal'] is not None:
        refusal_text, refusal_reason = ctx['refusal']
        yield {
            'event': 'meta',
            'data': {
                'question_type': q_type,
                'policy_id': clean_pid,
                'policy_title': policy_title,
                'refused': True,
                'refusal_reason': refusal_reason,
                'zero_token': True,
            },
        }
        if cancel_event is not None and cancel_event.is_set():
            return
        out = _persist_qa(
            session,
            tenant_id=tid,
            enterprise_id=ent.id if ent is not None else None,
            policy_id=clean_pid,
            policy_title=policy_title,
            question=clean_q,
            question_type=q_type,
            answer=refusal_text,
            refused=True,
            refusal_reason=refusal_reason,
            citations=[],
            facts=[],
            policy_version=policy_version,
            model_env=None,
            model_name=None,
            actor=actor,
            latency_ms=int(round((time.perf_counter() - t0) * 1000)),
        )
        session.commit()
        yield {'event': 'done', 'data': out}
        return

    client, model_env, model_name = _resolve_qa_llm_client(llm_client)
    history = _load_qa_history(session, tid, clean_pid, history_turns)
    ev_pol_map = {
        ev.candidate.policy_id: pol_map[ev.candidate.policy_id]
        for ev in evidence
        if ev.candidate.policy_id in pol_map
    }
    messages = _build_qa_stream_messages(clean_q, q_type, evidence, ev_pol_map, prof, history=history)
    sanitized_messages, _stats = sanitize_chat_messages(messages)

    yield {
        'event': 'meta',
        'data': {
            'question_type': q_type,
            'policy_id': clean_pid,
            'policy_title': policy_title,
            'refused': False,
            'zero_token': False,
        },
    }

    hook_attached = attach_llm_usage_hook(
        client,
        session,
        tenant_id=tid,
        user_id=(actor or {}).get('uid'),
        module='qa',
        target_id=clean_pid or 'multi_policy',
    )

    filt = _StreamDelimiterFilter()
    final_resp: Any = None
    stream_gen: Any = None
    used_call_type = 'chat_stream'
    cancelled = False

    try:
        chat_stream_fn = getattr(client, 'chat_stream', None)
        if callable(chat_stream_fn):
            stream_gen = chat_stream_fn(
                sanitized_messages,
                model_tier='flagship',
                reasoning_effort='low',
            )
            for chunk_evt in stream_gen:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    return
                if not isinstance(chunk_evt, dict):
                    continue
                ev_type = chunk_evt.get('type')
                if ev_type == 'delta':
                    piece = str(chunk_evt.get('text') or '')
                    emit = filt.feed(piece)
                    if emit:
                        yield {'event': 'delta', 'data': {'text': emit}}
                elif ev_type == 'final':
                    final_resp = chunk_evt.get('response')
        else:
            used_call_type = 'chat'
            final_resp = client.chat(
                sanitized_messages,
                model_tier='flagship',
                reasoning_effort='low',
                temperature=0.1,
            )
            raw_c = getattr(final_resp, 'content', None)
            if raw_c is None:
                raw_c = final_resp.get('content', '') if isinstance(final_resp, dict) else str(final_resp or '')
            emit = filt.feed(str(raw_c or ''))
            if emit:
                yield {'event': 'delta', 'data': {'text': emit}}
    except GeneratorExit:
        cancelled = True
        raise
    except Exception as exc:
        yield {
            'event': 'error',
            'data': {'code': 'llm_call_failed', 'message': f'模型流式调用失败：{type(exc).__name__}'},
        }
        return
    finally:
        if stream_gen is not None and callable(getattr(stream_gen, 'close', None)):
            try:
                stream_gen.close()
            except Exception:
                pass
        if hook_attached and callable(getattr(client, 'set_usage_hook', None)):
            try:
                client.set_usage_hook(None)
            except Exception:
                pass

    if cancelled or (cancel_event is not None and cancel_event.is_set()):
        return

    # 仅在未挂载 usage_hook 时兜底记账，避免与 chat_stream 内置 hook 双重计费
    if not hook_attached and final_resp is not None:
        record_usage_fallback(
            session,
            final_resp,
            tenant_id=tid,
            user_id=(actor or {}).get('uid'),
            module='qa',
            target_id=clean_pid or 'multi_policy',
            model_name=model_name,
            call_type=used_call_type,
        )

    try:
        answer_text, raw_citations = _parse_stream_output(filt.full_raw)
    except Exception:
        session.add(AuditLog(
            user_name=str((actor or {}).get('sub') or 'user'),
            role=str((actor or {}).get('role') or 'user'),
            tenant_id=tid,
            action='qa_citation_rejected',
            target=clean_pid or 'multi_policy',
            detail=json.dumps({'reason': 'invalid_stream_output'}, ensure_ascii=False),
            created_at=datetime.now(),
        ))
        out = _persist_qa(
            session,
            tenant_id=tid,
            enterprise_id=ent.id if ent is not None else None,
            policy_id=clean_pid,
            policy_title=policy_title,
            question=clean_q,
            question_type=q_type,
            answer=_CITATION_FAILED_REFUSAL_TEXT,
            refused=True,
            refusal_reason='citation_verification_failed',
            citations=[],
            facts=[],
            policy_version=policy_version,
            model_env=model_env,
            model_name=model_name,
            actor=actor,
            latency_ms=int(round((time.perf_counter() - t0) * 1000)),
        )
        session.commit()
        yield {'event': 'done', 'data': out}
        return

    gate_payload: dict[str, Any] = {
        'policy_id': clean_pid,
        'answer': answer_text,
        'citations': raw_citations,
    }
    if clean_pid and q_type == 'version_comparison':
        gate_payload['allowed_policy_ids'] = list(scope_policy_ids)
    gate = validate_qa_citations(session, tid, gate_payload)
    if not gate['accepted']:
        session.add(AuditLog(
            user_name=str((actor or {}).get('sub') or 'user'),
            role=str((actor or {}).get('role') or 'user'),
            tenant_id=tid,
            action='qa_citation_rejected',
            target=clean_pid or 'multi_policy',
            detail=json.dumps({'errors': [e.get('code') for e in gate['hard_errors']]}, ensure_ascii=False),
            created_at=datetime.now(),
        ))
        out = _persist_qa(
            session,
            tenant_id=tid,
            enterprise_id=ent.id if ent is not None else None,
            policy_id=clean_pid,
            policy_title=policy_title,
            question=clean_q,
            question_type=q_type,
            answer=_CITATION_FAILED_REFUSAL_TEXT,
            refused=True,
            refusal_reason='citation_verification_failed',
            citations=[],
            facts=gate['facts'],
            policy_version=policy_version,
            model_env=model_env,
            model_name=model_name,
            actor=actor,
            latency_ms=int(round((time.perf_counter() - t0) * 1000)),
        )
        session.commit()
        yield {'event': 'done', 'data': out}
        return

    out = _persist_qa(
        session,
        tenant_id=tid,
        enterprise_id=ent.id if ent is not None else None,
        policy_id=clean_pid,
        policy_title=policy_title,
        question=clean_q,
        question_type=q_type,
        answer=answer_text,
        refused=False,
        refusal_reason=None,
        citations=gate['citations'],
        facts=gate['facts'],
        policy_version=policy_version,
        model_env=model_env,
        model_name=model_name,
        actor=actor,
        latency_ms=int(round((time.perf_counter() - t0) * 1000)),
        has_uncertain_semantics=bool(gate['has_uncertain_semantics']),
    )
    session.commit()
    yield {'event': 'done', 'data': out}


def list_qa_records(
    session: Session,
    tenant_id: int,
    *,
    policy_id: Optional[str] = None,
    profile_id: Optional[int] = None,
    question_type: Optional[str] = None,
    refused: Optional[bool] = None,
) -> dict[str, Any]:
    tid = int(tenant_id)
    query = session.query(QaRecord).filter(QaRecord.tenant_id == tid)
    if policy_id and policy_id.strip():
        query = query.filter(QaRecord.policy_id == policy_id.strip())
    if profile_id is not None:
        prof = (
            session.query(EnterpriseProfile)
            .filter(EnterpriseProfile.id == int(profile_id), EnterpriseProfile.tenant_id == tid)
            .first()
        )
        if prof is None:
            raise EnterpriseServiceError(404, 'enterprise_not_found', '企业画像不存在')
        query = query.filter(QaRecord.enterprise_id == prof.enterprise_id)
    if question_type and question_type.strip():
        query = query.filter(QaRecord.question_type == question_type.strip())
    if refused is not None:
        query = query.filter(QaRecord.refused.is_(bool(refused)))

    rows = query.order_by(QaRecord.id.desc()).limit(100).all()
    pids = list({r.policy_id for r in rows if r.policy_id})
    title_map = (
        dict(session.query(Policy.policy_id, Policy.title).filter(Policy.policy_id.in_(pids)).all())
        if pids else {}
    )
    return {
        'items': [_serialize_qa_record(r, policy_title=title_map.get(r.policy_id or '')) for r in rows],
        'total': len(rows),
    }


def get_qa_record(session: Session, tenant_id: int, record_id: int) -> dict[str, Any]:
    row = (
        session.query(QaRecord)
        .filter(QaRecord.id == int(record_id), QaRecord.tenant_id == int(tenant_id))
        .first()
    )
    if row is None:
        raise EnterpriseServiceError(404, 'qa_record_not_found', '问答记录不存在')
    title = None
    if row.policy_id:
        pol = session.get(Policy, row.policy_id)
        title = pol.title if pol is not None else None
    return _serialize_qa_record(row, policy_title=title)
