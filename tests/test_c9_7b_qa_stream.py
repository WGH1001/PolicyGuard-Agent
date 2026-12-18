# -*- coding: utf-8 -*-
"""C9.7b · 按政策分会话流式多轮问答、分隔符尾缓冲、引用闸门覆盖与断连中止（100% 离线）。"""
from __future__ import annotations

import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from backend import models as m
from backend.schemas import QaAskStreamIn
from backend.services.qa import (
    _CITATION_FAILED_REFUSAL_TEXT,
    _StreamDelimiterFilter,
    _load_qa_history,
    _parse_stream_output,
    ask_policy_qa,
    ask_policy_qa_stream,
)
from core.llm_gateway import LLMClient, LLMResponse
from core.text_normalize import extract_text_legacy, sha256_bytes, sha256_text

ROOT = Path(__file__).resolve().parents[1]


def _seed_qa_stream_fixture(session_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    storage = tmp_path / 'qa_stream_storage'
    storage.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('PI_STORAGE_ROOT', str(storage))
    monkeypatch.setenv('PI_DATA_ROOT', str(tmp_path / 'no_data'))

    clause_text = '第一条 北京市软件和信息技术服务业企业申请高新技术企业认定时，研发费用占比不低于5%。'
    clause_text_b = '第一条 辽宁省支持科技型中小企业开展核心技术研发并给予专项资金补助。'

    with session_factory() as session:
        adm = session.query(m.User).filter_by(username='admin').first()
        tid = int(adm.tenant_id)
        uid = int(adm.id)

        session.merge(m.Region(region_code='000000', region_name='全国', level='national'))
        session.merge(m.Region(region_code='110000', region_name='北京市', parent_code='000000', level='provincial'))
        session.merge(m.Region(region_code='210000', region_name='辽宁省', parent_code='000000', level='provincial'))
        session.merge(m.Industry(industry_code='I', industry_name='信息传输、软件和信息技术服务业', is_selectable=False))
        session.merge(m.Industry(industry_code='I65', industry_name='软件和信息技术服务业', parent_code='I', is_selectable=True))
        session.flush()

        other_tenant = session.query(m.Tenant).filter_by(code='tenant-other-qa').first()
        if other_tenant is None:
            other_tenant = m.Tenant(code='tenant-other-qa', name='其他隔离租户', is_active=True)
            session.add(other_tenant)
            session.flush()

        for pid, title, text, region_code, region_name in (
            ('POL-QAS-A', '北京市高企认定管理办法', clause_text, '110000', '北京市'),
            ('POL-QAS-B', '辽宁省科技型中小企业办法', clause_text_b, '210000', '辽宁省'),
        ):
            rel_key = f'policies/{pid}/body.txt'
            fp = storage / rel_key
            fp.parent.mkdir(parents=True, exist_ok=True)
            raw = text.encode('utf-8')
            fp.write_bytes(raw)
            fsha = sha256_bytes(raw)
            ext = extract_text_legacy(raw, '.txt')
            session.merge(m.Policy(
                policy_id=pid,
                title=title,
                issuer='主管部门',
                policy_type='资质认定',
                region_code=region_code,
                region_name=region_name,
                status='active',
                source_url=f'https://www.beijing.gov.cn/{pid.lower()}',
                content_status='full_text',
                auto_interpretation_enabled=True,
                raw_text=ext,
                raw_text_available=True,
                raw_text_sha256=sha256_text(ext),
            ))
            session.flush()
            fid = f'F-{pid}'
            session.merge(m.PolicyFile(
                file_id=fid,
                policy_id=pid,
                role='body',
                storage_key=rel_key,
                sha256=fsha,
                extracted_sha256=fsha,
                extracted_text=ext,
                mime_type='text/plain',
                parse_status='parsed',
                origin='legacy',
                source_url=f'https://www.beijing.gov.cn/{pid.lower()}-file',
            ))
            session.flush()
            session.merge(m.PolicyClause(
                clause_id=f'CL-{pid}-1',
                policy_id=pid,
                file_id=fid,
                seq=1,
                clause_no='第一条',
                char_start=0,
                char_end=len(ext),
                text=ext,
                source_sha256=fsha,
            ))

        session.commit()
        return {
            'tenant_id': tid,
            'other_tenant_id': int(other_tenant.id),
            'user_id': uid,
            'clause_a_text': clause_text,
            'clause_a_id': 'CL-POL-QAS-A-1',
        }


def _seed_confirmed_enterprise(session_factory, tenant_id: int) -> int:
    with session_factory() as session:
        ent = m.Enterprise(
            tenant_id=tenant_id,
            name='北京双湃智安测试企业',
            region_code='110000',
            industry_code='I65',
            profile_status='confirmed',
            is_active=True,
        )
        session.add(ent)
        session.flush()
        session.add(m.EnterpriseProfile(
            tenant_id=tenant_id,
            enterprise_id=ent.id,
            region_code='110000',
            industry_code='I65',
            scale='中小企业',
            qualifications=['高新技术企业'],
            keywords=['软件', '研发'],
        ))
        session.commit()
        return int(ent.id)


def _parse_sse_blocks(body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in body.strip().split('\n\n'):
        if not block.strip():
            continue
        ev_name = 'message'
        data_lines: list[str] = []
        for ln in block.splitlines():
            if ln.startswith('event:'):
                ev_name = ln[6:].strip()
            elif ln.startswith('data:'):
                data_lines.append(ln[5:].strip())
        if data_lines:
            events.append((ev_name, json.loads('\n'.join(data_lines))))
    return events


class _ClosableStreamIter:
    def __init__(self, chunks: list):
        self._chunks = list(chunks)
        self._idx = 0
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self._idx >= len(self._chunks):
            raise StopIteration
        item = self._chunks[self._idx]
        self._idx += 1
        return item

    def close(self):
        self.closed = True


class _FakeStreamLlmClient:
    def __init__(self, deltas: list[str], *, fire_hook: bool = True, prompt_tokens: int = 120, completion_tokens: int = 40):
        self.deltas = list(deltas)
        self.fire_hook = fire_hook
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.seen_messages: list[list[dict]] = []
        self.stream_closed = False
        self._hook = None

    def set_usage_hook(self, cb):
        self._hook = cb

    def chat_stream(self, messages, *, model_tier='flagship', reasoning_effort=None):
        self.seen_messages.append(messages)
        try:
            for d in self.deltas:
                yield {'type': 'delta', 'text': d}
            if self.fire_hook and self._hook is not None:
                self._hook({
                    'model_name': 'mock-stream-model',
                    'call_type': 'chat_stream',
                    'prompt_tokens': self.prompt_tokens,
                    'completion_tokens': self.completion_tokens,
                    'total_tokens': self.prompt_tokens + self.completion_tokens,
                    'estimated_cost': None,
                    'currency': 'CNY',
                    'pricing_matched': False,
                    'usage_estimated': False,
                })
            full = ''.join(self.deltas)
            yield {
                'type': 'final',
                'response': LLMResponse(
                    content=full,
                    model='mock-stream-model',
                    prompt_tokens=self.prompt_tokens,
                    completion_tokens=self.completion_tokens,
                ),
            }
        finally:
            self.stream_closed = True


def test_llm_gateway_chat_stream_closes_upstream_iter_on_abort() -> None:
    fake_chunks = [
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content='第一段'))], usage=None),
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content='第二段'))], usage=None),
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content='第三段'))], usage=None),
    ]
    closable = _ClosableStreamIter(fake_chunks)

    client = LLMClient.__new__(LLMClient)
    client.use_openai = True
    client.models = {'flagship': 'mock-inner', 'flash': 'mock-inner'}
    client.supports_vision = False
    client.supports_reasoning_effort = True
    client.max_tokens = None
    client._lock = threading.Lock()
    client._usage = {'prompt_tokens': 0, 'completion_tokens': 0, 'calls': 0, 'cost': 0.0, 'by_model': {}}
    client._usage_hook = None
    client.default_reasoning_effort = None
    client.reasoning_effort_map = {}
    client.chat_options = {}
    client.pricing = {}
    client.client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **_kw: closable),
        ),
    )

    gen = client.chat_stream([{'role': 'user', 'content': '测试中断'}], model_tier='flagship')
    first = next(gen)
    assert first == {'type': 'delta', 'text': '第一段'}
    assert closable.closed is False
    gen.close()
    assert closable.closed is True


def test_stream_delimiter_filter_handles_split_chunks_and_json_fallback() -> None:
    filt = _StreamDelimiterFilter()
    pieces = [
        '根据北京市高新技术企业认定管理办法，',
        '企业研发费用占比不低于5%。',
        '\n---CIT',
        'ATIONS_',
        'JSON---\n',
        '{"citations":[{"clause_id":"CL-1","char_start":0,"char_end":5,"quote":"第一条"}]}',
    ]
    emitted = ''.join(filt.feed(p) for p in pieces)
    assert '---' not in emitted
    assert 'CITATIONS' not in emitted
    assert 'citations' not in emitted
    assert '根据北京市高新技术企业认定管理办法' in emitted
    ans, cits = _parse_stream_output(filt.full_raw)
    assert '5%' in ans
    assert isinstance(cits, list) and len(cits) == 1

    # 整体 JSON 兜底：不向前端吐原始花括号
    json_filt = _StreamDelimiterFilter()
    json_out = (
        json_filt.feed('{"answer":"总体回答内容",')
        + json_filt.feed('"citations":[{"clause_id":"CL-1","char_start":0,"char_end":3,"quote":"第一条"}]}')
    )
    assert json_out == ''
    ans2, cits2 = _parse_stream_output(json_filt.full_raw)
    assert ans2 == '总体回答内容'
    assert isinstance(cits2, list) and len(cits2) == 1


def test_qa_stream_zero_token_interceptors_and_http_guards(
    client,
    session_factory,
    admin_token,
    auth_headers,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    meta = _seed_qa_stream_fixture(session_factory, tmp_path, monkeypatch)
    monkeypatch.delenv('PRIVATE_API_KEY', raising=False)

    # 未登录 401；禁止 query/body 传 tenant_id
    assert client.post('/api/qa/ask/stream', json={'question': '研发费用占比'}).status_code == 401
    assert client.post(
        '/api/qa/ask/stream?tenant_id=1',
        json={'question': '研发费用占比', 'policy_id': 'POL-QAS-A'},
        headers=auth_headers(admin_token),
    ).status_code == 422
    assert client.post(
        '/api/qa/ask/stream',
        json={'question': '研发费用占比', 'policy_id': 'POL-QAS-A', 'tenant_id': 1},
        headers=auth_headers(admin_token),
    ).status_code == 422

    # schema 限制 history_turns 0..5
    with pytest.raises(ValidationError):
        QaAskStreamIn(question='测试', history_turns=6)

    cases = [
        ('双湃智安符合专精特新小巨人吗？', 'qualification_judgment_forbidden'),
        ('这个政策的新旧版本有什么变化？', 'no_comparable_version'),
        ('量子引力太空采矿补贴标准是什么？', 'no_evidence_found'),
        ('这个政策跟我司地区和行业有什么关系？', 'profile_required_for_relation'),
    ]
    for q_txt, expected_reason in cases:
        with client.stream(
            'POST',
            '/api/qa/ask/stream',
            json={'question': q_txt, 'policy_id': 'POL-QAS-A', 'history_turns': 3},
            headers=auth_headers(admin_token),
        ) as resp:
            assert resp.status_code == 200
            assert 'text/event-stream' in resp.headers.get('content-type', '')
            assert resp.headers.get('cache-control') == 'no-cache'
            assert resp.headers.get('x-accel-buffering') == 'no'
            raw_body = resp.read().decode('utf-8')
        events = _parse_sse_blocks(raw_body)
        assert events[0][0] == 'meta'
        assert events[0][1]['zero_token'] is True
        assert events[-1][0] == 'done'
        assert events[-1][1]['refused'] is True
        assert events[-1][1]['refusal_reason'] == expected_reason

    with session_factory() as session:
        assert session.query(m.LlmUsageLog).count() == 0
        assert session.query(m.QaRecord).filter_by(tenant_id=meta['tenant_id']).count() == 4


def test_qa_stream_history_isolation_citation_gate_billing_and_cancel(
    session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    meta = _seed_qa_stream_fixture(session_factory, tmp_path, monkeypatch)
    tid = meta['tenant_id']
    other_tid = meta['other_tenant_id']
    uid = meta['user_id']
    clause_text = meta['clause_a_text']
    clause_id = meta['clause_a_id']

    with session_factory() as session:
        # 写入多条历史：含 4 条同政策有效问答、1 条拒答、1 条他政策、1 条跨租户
        for idx in range(1, 5):
            session.add(m.QaRecord(
                tenant_id=tid,
                policy_id='POL-QAS-A',
                question=f'历史有效问题-{idx}',
                question_type='policy_fact',
                answer=f'历史有效回答-{idx}',
                refused=False,
                citations=[],
                facts=[],
                created_by='admin',
            ))
        session.add(m.QaRecord(
            tenant_id=tid,
            policy_id='POL-QAS-A',
            question='被拒答历史问题',
            question_type='qualification_blocked',
            answer='被拒答内容绝对不应进入上下文',
            refused=True,
            refusal_reason='qualification_judgment_forbidden',
            citations=[],
            facts=[],
            created_by='admin',
        ))
        session.add(m.QaRecord(
            tenant_id=tid,
            policy_id='POL-QAS-B',
            question='B政策问题',
            question_type='policy_fact',
            answer='B政策回答不应进入A会话上下文',
            refused=False,
            citations=[],
            facts=[],
            created_by='admin',
        ))
        session.add(m.QaRecord(
            tenant_id=other_tid,
            policy_id='POL-QAS-A',
            question='他租户问题',
            question_type='policy_fact',
            answer='他租户回答绝对不应泄漏',
            refused=False,
            citations=[],
            facts=[],
            created_by='other',
        ))
        session.commit()

        # 核查 _load_qa_history(history_turns=3) 精确截取最近 3 条有效同租户同政策问答
        hist = _load_qa_history(session, tid, 'POL-QAS-A', 3)
        assert [h[0] for h in hist] == ['历史有效问题-2', '历史有效问题-3', '历史有效问题-4']

        # 1. 合法流式回答：验证分隔符跨 chunk 隐藏 + 单次记账无重复 + 多轮上下文注入
        quote = '研发费用占比不低于5%'
        start = clause_text.index(quote)
        end = start + len(quote)
        cite_json = json.dumps({
            'citations': [{
                'clause_id': clause_id,
                'char_start': start,
                'char_end': end,
                'quote': quote,
            }],
        }, ensure_ascii=False)
        ok_llm = _FakeStreamLlmClient([
            '依据第一条原文，',
            '北京市软件企业研发费用占比不低于5%。',
            '\n---CITAT',
            'IONS_JSON---\n',
            cite_json,
        ], fire_hook=True)

        evts_ok = list(ask_policy_qa_stream(
            session,
            tid,
            '研发费用占比要求是多少？',
            policy_id='POL-QAS-A',
            history_turns=3,
            actor={'sub': 'admin', 'role': 'admin', 'uid': uid, 'tenant_id': tid},
            llm_client=ok_llm,
        ))
        delta_joined = ''.join(e['data']['text'] for e in evts_ok if e['event'] == 'delta')
        assert '---' not in delta_joined and 'CITATIONS' not in delta_joined
        done_ok = evts_ok[-1]
        assert done_ok['event'] == 'done'
        assert done_ok['data']['refused'] is False
        assert '5%' in done_ok['data']['answer']
        assert len(done_ok['data']['citations']) == 1

        sent_blob = json.dumps(ok_llm.seen_messages[0], ensure_ascii=False)
        assert '历史有效问题-2' in sent_blob and '历史有效问题-4' in sent_blob
        assert '历史有效问题-1' not in sent_blob
        assert '被拒答内容绝对不应进入上下文' not in sent_blob
        assert 'B政策回答不应进入A会话上下文' not in sent_blob
        assert '他租户回答绝对不应泄漏' not in sent_blob

        # 精确仅 1 条用量记账（无双重计费）
        usage_rows = session.query(m.LlmUsageLog).filter_by(module='qa').all()
        assert len(usage_rows) == 1
        assert usage_rows[0].call_type == 'chat_stream'

        # 2. 流结束引用闸门失败：覆盖气泡为拒答文案，绝不落库脏正文，且写审计
        bad_llm = _FakeStreamLlmClient([
            '保证最高可获批99999万元人民币！',
            '\n---CITATIONS_JSON---\n',
            json.dumps({'citations': [{'clause_id': clause_id, 'char_start': 0, 'char_end': 5, 'quote': '伪造引文'}]}, ensure_ascii=False),
        ], fire_hook=True)
        evts_bad = list(ask_policy_qa_stream(
            session,
            tid,
            '研发费用补贴有多少？',
            policy_id='POL-QAS-A',
            history_turns=0,
            actor={'sub': 'admin', 'role': 'admin', 'uid': uid, 'tenant_id': tid},
            llm_client=bad_llm,
        ))
        done_bad = evts_bad[-1]
        assert done_bad['event'] == 'done'
        assert done_bad['data']['refused'] is True
        assert done_bad['data']['refusal_reason'] == 'citation_verification_failed'
        assert done_bad['data']['answer'] == _CITATION_FAILED_REFUSAL_TEXT
        assert done_bad['data']['citations'] == []

        saved_bad = session.get(m.QaRecord, done_bad['data']['id'])
        assert saved_bad is not None
        assert saved_bad.answer == _CITATION_FAILED_REFUSAL_TEXT
        assert '99999' not in (saved_bad.answer or '')
        audit_row = session.query(m.AuditLog).filter_by(action='qa_citation_rejected').first()
        assert audit_row is not None

        # 3. 断连/手动停止：立刻关闭 stream_gen 且不向 qa_records 写入半截记录
        before_cnt = session.query(m.QaRecord).filter_by(tenant_id=tid).count()
        cancel_ev = threading.Event()
        stop_llm = _FakeStreamLlmClient([
            '这是一段很长且会被手动停止的流式文本前半部分。',
            '第二段文本不应被消费。',
            '第三段文本不应被消费。',
        ], fire_hook=False)
        gen = ask_policy_qa_stream(
            session,
            tid,
            '研发费用占比要求是什么？',
            policy_id='POL-QAS-A',
            actor={'sub': 'admin', 'role': 'admin', 'uid': uid, 'tenant_id': tid},
            llm_client=stop_llm,
            cancel_event=cancel_ev,
        )
        first_evt = next(gen)
        assert first_evt['event'] == 'meta'
        second_evt = next(gen)
        assert second_evt['event'] == 'delta'
        cancel_ev.set()
        rest = list(gen)
        assert rest == []
        assert stop_llm.stream_closed is True
        assert session.query(m.QaRecord).filter_by(tenant_id=tid).count() == before_cnt

        # 4. 原有同步 ask_policy_qa 契约回归
        _seed_confirmed_enterprise(session_factory, tid)
        sync_llm = SimpleNamespace(
            chat=lambda *_a, **_kw: LLMResponse(
                content=json.dumps({
                    'answer': '依据原文，研发费用占比不低于5%。',
                    'citations': [{
                        'clause_id': clause_id,
                        'char_start': start,
                        'char_end': end,
                        'quote': quote,
                    }],
                }, ensure_ascii=False),
                model='mock-sync',
                prompt_tokens=80,
                completion_tokens=30,
            ),
        )
        sync_res = ask_policy_qa(
            session,
            tid,
            '研发费用占比是多少？',
            policy_id='POL-QAS-A',
            actor={'sub': 'admin', 'role': 'admin', 'uid': uid, 'tenant_id': tid},
            llm_client=sync_llm,
        )
        session.commit()
        assert sync_res['refused'] is False
        assert len(sync_res['citations']) == 1


def test_frontend_qa_stream_sources_and_markers() -> None:
    sse_ts = ROOT / 'frontend/src/api/sse.ts'
    if sse_ts.is_file():
        s_txt = sse_ts.read_text(encoding='utf-8')
        assert 'ReadableStream' in s_txt
        assert 'AbortController' in s_txt
        assert 'policyguard_auth' in s_txt

    qa_vue = ROOT / 'frontend/src/views/QaView.vue'
    if qa_vue.is_file():
        q_txt = qa_vue.read_text(encoding='utf-8')
        assert '全库综合政策问答' in q_txt
        assert '停止生成' in q_txt
        assert '重新生成' in q_txt
        assert '已手动停止生成（未保存）' in q_txt
        assert 'askStream' in q_txt
