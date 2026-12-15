# -*- coding: utf-8 -*-
"""C6 · 离线自适应政策条款检索器（Level 1 Okapi BM25 + 中文 2/3-gram + 政策同义词）。

设计铁律：
1. 100% 离线确定性（无随机、无时间戳参与打分、同输入必同输出）；
2. 仅检索传入的 full_text 可用条款候选，严禁将 link_only 政策纳入证据池；
3. 若配置向量客户端（Level 2）且调用失败，安全停留在 Level 1，离线环境零报错；
4. 低于相关性阈值返回空列表，由上层确定性触发 0-Token 拒答（no_evidence_found）；
5. 库模块严禁标准输出打印。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
import re
from typing import Any, Optional, Sequence

_STOP_CHARS = frozenset(
    '的了是在有和与及或等将对由按向于之其但而若如则被把为以可也应当可以或者以及吗呢啊吧嘛呀么'
    '请帮我你他她它这那哪个什么怎么怎样多少能否可以是否'
)

# 政策领域同义词双向扩展组
_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ('高企', '高新技术企业'),
    ('加计扣除', '研发费用', '研发加计扣除', '税前加计扣除'),
    ('专精特新', '专精特新中小企业', '小巨人', '专精特新小巨人'),
    ('科小', '国科小', '科技型中小企业'),
    ('网安', '网络安全', '网络安全法'),
    ('数安', '数据安全', '网络数据安全'),
    ('个保', '个人信息保护', '合规审计'),
    ('跨境', '数据跨境', '数据出境'),
    ('贴息', '质押融资', '知识产权金融', '融资支持'),
    ('创新券', '算力创新券', '科技条件平台'),
    ('孵化器', '科技企业孵化器', '办公空间', '租金', '房租'),
    ('人工智能', 'ai', '大模型', '智能体'),
    ('软件企业', '集成电路', '信软'),
    ('高精尖', '高精尖产业', '财政补贴', '资助', '奖励'),
    ('留创', '留学人员', '回国创业'),
    ('版本', '旧版', '新版', '修订', '修订版'),
)

_TOKEN_WORD_RE = re.compile(r'[A-Za-z0-9]+|[\u4e00-\u9fff]+')
_CLAUSE_NO_RE = re.compile(r'第[〇零一二三四五六七八九十百千万0-9]+[条章节款]')
_DOC_NO_RE = re.compile(
    r'[\u4e00-\u9fffA-Za-z]+(?:〔\d{4}〕|﹝\d{4}﹞|［\d{4}］|\[(?:\d{4})\]|【\d{4}】)\s*\d+\s*号'
)

DEFAULT_MIN_SCORE = 1.6


@dataclass(frozen=True)
class ClauseCandidate:
    """检索候选条款轻量载体。"""
    clause_id: str
    policy_id: str
    policy_title: str
    policy_status: str
    document_no: str
    clause_no: str
    seq: int
    char_start: int
    char_end: int
    text: str
    source_url: Optional[str] = None
    page_no: Optional[str] = None


@dataclass(frozen=True)
class RetrievedEvidence:
    """检索命中证据（含确定性得分与命中的同义词/核心词）。"""
    candidate: ClauseCandidate
    score: float
    matched_terms: tuple[str, ...]
    level: str = 'L1_BM25'


def _expand_query_synonyms(text: str) -> tuple[str, list[str]]:
    low = (text or '').lower()
    extras: list[str] = []
    for group in _SYNONYM_GROUPS:
        if any(term.lower() in low for term in group):
            for term in group:
                if term.lower() not in low:
                    extras.append(term)
    return text + (' ' + ' '.join(extras) if extras else ''), extras


def tokenize_zh_policy(text: str) -> list[str]:
    """提取英文/数字词元及中文 2-gram / 3-gram（去单字停用词干扰）。"""
    tokens: list[str] = []
    for seg in _TOKEN_WORD_RE.findall((text or '').lower()):
        if seg.isascii():
            if len(seg) >= 2 or seg.isdigit():
                tokens.append(seg)
            continue
        cleaned = ''.join(ch for ch in seg if ch not in _STOP_CHARS)
        if not cleaned:
            continue
        if len(cleaned) == 1:
            tokens.append(cleaned)
            continue
        for n in (2, 3):
            if len(cleaned) >= n:
                for i in range(len(cleaned) - n + 1):
                    tokens.append(cleaned[i:i + n])
    return tokens


def _query_anchor_terms(question: str) -> list[str]:
    """提取问题中具有区分度的中文/数字核心词（用于门槛判定，避免泛词误召回）。"""
    anchors: list[str] = []
    raw = (question or '').strip()
    if not raw:
        return anchors
    for seg in _TOKEN_WORD_RE.findall(raw.lower()):
        if seg.isascii():
            if len(seg) >= 2:
                anchors.append(seg)
            continue
        cleaned = ''.join(ch for ch in seg if ch not in _STOP_CHARS)
        if len(cleaned) >= 2:
            # 切取连续 2-gram 作为核心锚点（避免整句连成超长串导致无法命中）
            for i in range(len(cleaned) - 1):
                anchors.append(cleaned[i:i + 2])
    # 追加已命中的同义词组全量词
    low = raw.lower()
    for group in _SYNONYM_GROUPS:
        if any(term.lower() in low for term in group):
            for term in group:
                anchors.append(term.lower())
    # 去重保序
    seen: set[str] = set()
    out: list[str] = []
    for a in anchors:
        if a and a not in seen:
            seen.add(a)
            out.append(a)
    return out


def retrieve_policy_clauses(
    question: str,
    candidates: Sequence[ClauseCandidate],
    *,
    top_k: int = 8,
    min_score: float = DEFAULT_MIN_SCORE,
    embedding_client: Any = None,
) -> list[RetrievedEvidence]:
    """离线 Level 1 Okapi BM25 + 2/3-gram + 同义词 + 条号/文号精确加权检索。"""
    clean_q = (question or '').strip()
    if not clean_q or not candidates:
        return []

    expanded_q, syn_extras = _expand_query_synonyms(clean_q)
    q_tokens = tokenize_zh_policy(expanded_q)
    if not q_tokens:
        return []
    q_unique = set(q_tokens)
    q_clauses = _CLAUSE_NO_RE.findall(clean_q)
    q_docnos = [re.sub(r'\s+', '', d) for d in _DOC_NO_RE.findall(clean_q)]
    q_anchors = _query_anchor_terms(clean_q)
    syn_lower = {s.lower() for s in syn_extras}

    # 构建文档语料（条款文本为主，标题/文号/条号辅助）
    doc_tfs: list[Counter[str]] = []
    doc_lens: list[int] = []
    df: Counter[str] = Counter()

    for cand in candidates:
        full_doc = f'{cand.policy_title}\n{cand.document_no}\n{cand.clause_no}\n{cand.text}'
        toks = tokenize_zh_policy(full_doc)
        tf = Counter(toks)
        doc_tfs.append(tf)
        doc_lens.append(len(toks))
        for tok in tf.keys():
            df[tok] += 1

    n_docs = len(candidates)
    avgdl = (sum(doc_lens) / n_docs) if n_docs > 0 else 1.0
    k1 = 1.5
    b = 0.75

    scored: list[RetrievedEvidence] = []
    for cand, tf, dlen in zip(candidates, doc_tfs, doc_lens):
        if dlen == 0:
            continue
        score = 0.0
        matched: list[str] = []
        for term in q_unique:
            freq = tf.get(term, 0)
            if freq <= 0:
                continue
            doc_freq = df.get(term, 0)
            idf = math.log((n_docs - doc_freq + 0.5) / (doc_freq + 0.5) + 1.0)
            denom = freq + k1 * (1.0 - b + b * (dlen / max(avgdl, 1.0)))
            tf_weight = (freq * (k1 + 1.0)) / max(denom, 1e-6)
            weight = 0.65 if term in syn_lower else 1.0
            score += idf * tf_weight * weight
            if len(term) >= 2:
                matched.append(term)

        # 精确结构加权（条款号 / 文号 / 政策核心词命中正文）
        cand_body_low = (cand.text or '').lower()
        cand_title_low = (cand.policy_title or '').lower()
        cand_docno_clean = re.sub(r'\s+', '', (cand.document_no or '')).lower()
        exact_boost = 0.0
        if q_clauses and any(qc in (cand.clause_no or '') or qc in (cand.text or '') for qc in q_clauses):
            exact_boost += 4.0
        if q_docnos and any(qd.lower() in cand_docno_clean or qd.lower() in cand_body_low for qd in q_docnos):
            exact_boost += 4.0

        anchor_hits = [a for a in q_anchors if a in cand_body_low or a in cand_title_low]
        if not anchor_hits and exact_boost <= 0.0:
            continue

        # 标题与正文直接命中多锚词给予稳定加分（保证短单政策追问稳定过阈值）
        body_anchor_hits = sum(1 for a in q_anchors if a in cand_body_low)
        exact_boost += min(body_anchor_hits, 4) * 0.45
        if any(a in cand_title_low for a in q_anchors):
            exact_boost += 0.5

        total = score + exact_boost
        if total < min_score:
            continue

        scored.append(RetrievedEvidence(
            candidate=cand,
            score=round(total, 4),
            matched_terms=tuple(sorted(set(matched + anchor_hits[:6]))[:8]),
            level='L1_BM25',
        ))

    # 确定性排序：分数降序 → 政策ID升序 → 条款序号升序
    scored.sort(key=lambda ev: (-ev.score, ev.candidate.policy_id, ev.candidate.seq))
    selected = scored[:max(1, int(top_k))]

    # Level 2 可选钩子（无 embedding_client 时自动停留 Level 1）
    if embedding_client is not None and selected:
        try:
            q_vec = embedding_client.embed([clean_q])[0]
            doc_vecs = embedding_client.embed([ev.candidate.text[:512] for ev in selected])
            if len(doc_vecs) == len(selected) and q_vec:
                def _cos(a: Sequence[float], b_vec: Sequence[float]) -> float:
                    na = math.sqrt(sum(x * x for x in a))
                    nb = math.sqrt(sum(y * y for y in b_vec))
                    if na <= 0 or nb <= 0:
                        return 0.0
                    return sum(x * y for x, y in zip(a, b_vec)) / (na * nb)

                reranked = [
                    RetrievedEvidence(
                        candidate=ev.candidate,
                        score=round(ev.score + max(0.0, _cos(q_vec, dv)) * 2.0, 4),
                        matched_terms=ev.matched_terms,
                        level='L2_HYBRID',
                    )
                    for ev, dv in zip(selected, doc_vecs)
                ]
                reranked.sort(key=lambda ev: (-ev.score, ev.candidate.policy_id, ev.candidate.seq))
                return reranked
        except Exception:
            return selected

    return selected
