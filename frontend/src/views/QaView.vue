<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { qaApi } from '@/api'
import type { CitationItem, QaPolicyOption, QaRecordItem } from '@/api/types'
import { useProfileStore } from '@/stores/profile'
import CitationPanel from '@/components/CitationPanel.vue'

interface LocalTurn {
  localId: string
  sessionKey: string
  policyId: string | null
  question: string
  answer: string
  questionType: string | null
  policyTitle: string | null
  streaming: boolean
  stopped: boolean
  refused: boolean
  refusalReason: string | null
  errorText: string | null
  createdAt: string
}

interface SessionSummary {
  key: string
  policyId: string | null
  title: string
  count: number
  lastTime: string | null
  status?: string
}

const GLOBAL_SESSION_KEY = '__ALL__'
const router = useRouter()
const profileStore = useProfileStore()

const loadingPolicies = ref(false)
const loadingHistory = ref(false)
const policyOptions = ref<QaPolicyOption[]>([])
const newSessionPolicyId = ref<string>('')
const extraPolicySessions = ref<string[]>([])
const historyItems = ref<QaRecordItem[]>([])
const activeSessionKey = ref<string>(GLOBAL_SESSION_KEY)
const questionText = ref('')
const historyTurns = ref<number>(3)

const isStreaming = ref(false)
const activeLocalTurn = ref<LocalTurn | null>(null)
const stoppedTurns = ref<LocalTurn[]>([])
let abortCurrentStream: (() => void) | null = null
const chatScrollRef = ref<HTMLElement | null>(null)
let seqCounter = 0

const QUICK_QUESTIONS = [
  '双湃智安符合专精特新小巨人吗？',
  '高新技术企业认定的研发费用占比要求是什么？',
  '研发费用税前加计扣除的比例标准是多少？',
  '北京市高新技术企业申请有什么地区与注册要求？',
]

const QUESTION_TYPE_LABELS: Record<string, string> = {
  qualification_blocked: '资格裁决拦截',
  policy_fact: '政策事实',
  policy_understanding: '政策理解',
  version_comparison: '新旧版本比较',
  profile_relation: '与地区和行业的关系',
  next_action: '下一步动作',
}

const REFUSAL_REASON_LABELS: Record<string, string> = {
  qualification_judgment_forbidden: '禁止资格裁决与结果承诺（已引导自评清单）',
  no_evidence_found: '未检索到直接原文依据',
  no_comparable_version: '库内暂无关联新旧版本对照原文',
  profile_required_for_relation: '需先确认激活企业画像',
  citation_verification_failed: '未通过逐字引用或事实核查（已整条拦截）',
}

function qTypeLabel(t: string | null): string {
  return (t && QUESTION_TYPE_LABELS[t]) || '政策事实'
}

function refusalLabel(r: string | null): string {
  return (r && REFUSAL_REASON_LABELS[r]) || '已拒答'
}

function formatShortTime(iso: string | null): string {
  if (!iso) return ''
  return iso.replace('T', ' ').slice(5, 16)
}

const policyOptionMap = computed(() => {
  const m = new Map<string, QaPolicyOption>()
  for (const opt of policyOptions.value) {
    m.set(opt.policy_id, opt)
  }
  return m
})

const sessionList = computed<SessionSummary[]>(() => {
  const globalRows = historyItems.value.filter((it) => !it.policy_id)
  const latestGlobal = globalRows[0]?.created_at || null
  const result: SessionSummary[] = [
    {
      key: GLOBAL_SESSION_KEY,
      policyId: null,
      title: '全库综合政策问答',
      count: globalRows.length,
      lastTime: latestGlobal,
    },
  ]

  const grouped = new Map<string, { title: string; count: number; lastTime: string | null; status?: string }>()
  for (const pid of extraPolicySessions.value) {
    const opt = policyOptionMap.value.get(pid)
    grouped.set(pid, {
      title: opt?.title || '指定政策问答',
      count: 0,
      lastTime: null,
      status: opt?.status,
    })
  }
  for (const it of historyItems.value) {
    if (!it.policy_id) continue
    const existing = grouped.get(it.policy_id)
    const opt = policyOptionMap.value.get(it.policy_id)
    if (existing) {
      existing.count += 1
      if (!existing.lastTime || (it.created_at && it.created_at > existing.lastTime)) {
        existing.lastTime = it.created_at
      }
      if (existing.title === '指定政策问答' && (it.policy_title || opt?.title)) {
        existing.title = it.policy_title || opt?.title || existing.title
      }
    } else {
      grouped.set(it.policy_id, {
        title: it.policy_title || opt?.title || '指定政策问答',
        count: 1,
        lastTime: it.created_at,
        status: opt?.status,
      })
    }
  }

  const policySessions = Array.from(grouped.entries()).map(([pid, info]) => ({
    key: pid,
    policyId: pid,
    title: info.title,
    count: info.count,
    lastTime: info.lastTime,
    status: info.status,
  }))
  policySessions.sort((a, b) => (b.lastTime || '').localeCompare(a.lastTime || ''))
  return [...result, ...policySessions]
})

const activeSession = computed<SessionSummary>(() =>
  sessionList.value.find((s) => s.key === activeSessionKey.value) || sessionList.value[0],
)

const activePolicyId = computed<string | null>(() =>
  activeSessionKey.value === GLOBAL_SESSION_KEY ? null : activeSessionKey.value,
)

const activeMessages = computed<QaRecordItem[]>(() => {
  const pid = activePolicyId.value
  const filtered = historyItems.value.filter((it) =>
    pid === null ? !it.policy_id : it.policy_id === pid,
  )
  // 对话流按时间正序展示（旧 -> 新）
  return [...filtered].sort((a, b) => a.id - b.id)
})

const activeStoppedTurns = computed<LocalTurn[]>(() =>
  stoppedTurns.value.filter((t) => t.sessionKey === activeSessionKey.value),
)

const activePendingTurn = computed<LocalTurn | null>(() =>
  activeLocalTurn.value && activeLocalTurn.value.sessionKey === activeSessionKey.value
    ? activeLocalTurn.value
    : null,
)

const hasAnyTurn = computed(
  () =>
    activeMessages.value.length > 0 ||
    activeStoppedTurns.value.length > 0 ||
    activePendingTurn.value !== null,
)

function scrollToBottom(): void {
  void nextTick(() => {
    const el = chatScrollRef.value
    if (el) {
      el.scrollTop = el.scrollHeight
    }
  })
}

function handleLocate(item: CitationItem): void {
  if (item.policy_id) {
    void router.push(`/policies/${encodeURIComponent(item.policy_id)}`)
  }
}

function stopStreaming(preservePartial = true): void {
  if (!isStreaming.value && !abortCurrentStream) return
  if (abortCurrentStream) {
    abortCurrentStream()
    abortCurrentStream = null
  }
  const cur = activeLocalTurn.value
  if (cur && cur.streaming && preservePartial) {
    stoppedTurns.value.push({
      ...cur,
      streaming: false,
      stopped: true,
    })
  }
  activeLocalTurn.value = null
  isStreaming.value = false
}

function switchSession(key: string): void {
  if (key === activeSessionKey.value) return
  if (isStreaming.value) {
    stopStreaming(true)
    ElMessage.info('已切换会话，上一条未完成的回答已停止')
  }
  activeSessionKey.value = key
  scrollToBottom()
}

function openNewPolicySession(pid: string): void {
  if (!pid) return
  if (!extraPolicySessions.value.includes(pid)) {
    extraPolicySessions.value.unshift(pid)
  }
  newSessionPolicyId.value = ''
  switchSession(pid)
}

async function fetchPolicies(): Promise<void> {
  loadingPolicies.value = true
  try {
    policyOptions.value = await qaApi.policies()
  } catch {
    policyOptions.value = []
  } finally {
    loadingPolicies.value = false
  }
}

async function fetchHistory(): Promise<void> {
  loadingHistory.value = true
  try {
    const res = await qaApi.records()
    historyItems.value = res.items || []
  } catch {
    historyItems.value = []
  } finally {
    loadingHistory.value = false
  }
}

function submitQuestion(preset?: string, isRegenerate = false): void {
  const q = (preset !== undefined ? preset : questionText.value).trim()
  if (!q) {
    ElMessage.warning('请输入问题后再发送')
    return
  }
  if (isStreaming.value) {
    stopStreaming(true)
  }

  if (preset === undefined && !isRegenerate) {
    questionText.value = ''
  }

  const sessKey = activeSessionKey.value
  const pid = activePolicyId.value
  const turn: LocalTurn = {
    localId: `local-${++seqCounter}`,
    sessionKey: sessKey,
    policyId: pid,
    question: q,
    answer: '',
    questionType: null,
    policyTitle: activeSession.value.policyId ? activeSession.value.title : null,
    streaming: true,
    stopped: false,
    refused: false,
    refusalReason: null,
    errorText: null,
    createdAt: new Date().toISOString(),
  }

  activeLocalTurn.value = turn
  isStreaming.value = true
  scrollToBottom()

  abortCurrentStream = qaApi.askStream(
    {
      question: q,
      policy_id: pid,
      history_turns: historyTurns.value,
    },
    {
      onMeta: (meta) => {
        if (!activeLocalTurn.value || activeLocalTurn.value.localId !== turn.localId) return
        activeLocalTurn.value.questionType = meta.question_type
        if (meta.policy_title) activeLocalTurn.value.policyTitle = meta.policy_title
        if (meta.refused) {
          activeLocalTurn.value.refused = true
          activeLocalTurn.value.refusalReason = meta.refusal_reason || null
        }
      },
      onDelta: (delta) => {
        if (!activeLocalTurn.value || activeLocalTurn.value.localId !== turn.localId) return
        if (delta.text) {
          activeLocalTurn.value.answer += delta.text
          scrollToBottom()
        }
      },
      onDone: (record) => {
        abortCurrentStream = null
        isStreaming.value = false
        activeLocalTurn.value = null
        if (!historyItems.value.some((it) => it.id === record.id)) {
          historyItems.value = [record, ...historyItems.value]
        }
        scrollToBottom()
      },
      onError: (err) => {
        abortCurrentStream = null
        isStreaming.value = false
        const cur = activeLocalTurn.value
        let friendly = err.message || '回答生成失败，请稍后重试'
        if (err.code === 'llm_not_configured' || err.code === 'strict_inner_policy_blocked') {
          friendly = '当前内网生成服务尚未完成配置，暂无法生成问答回复。'
        } else if (err.code === 'no_active_enterprise' || err.code === 'profile_not_confirmed') {
          friendly = `${err.message}（也可在左侧新建并选定单条政策进行客观事实提问）`
        }
        if (cur && cur.localId === turn.localId) {
          stoppedTurns.value.push({
            ...cur,
            streaming: false,
            stopped: true,
            errorText: friendly,
          })
          activeLocalTurn.value = null
        }
        ElMessage.warning(friendly)
        scrollToBottom()
      },
    },
  )
}

function regenerateFromQuestion(question: string): void {
  submitQuestion(question, true)
}

function removeStoppedTurn(localId: string): void {
  stoppedTurns.value = stoppedTurns.value.filter((t) => t.localId !== localId)
}

function handleComposerKeydown(ev: Event | KeyboardEvent): void {
  const kev = ev as KeyboardEvent
  if ((kev.ctrlKey || kev.metaKey) && kev.key === 'Enter') {
    kev.preventDefault()
    if (!isStreaming.value) {
      submitQuestion()
    }
  }
}

onMounted(() => {
  void profileStore.fetchActive()
  void fetchPolicies()
  void fetchHistory()
})

onBeforeUnmount(() => {
  stopStreaming(false)
})
</script>

<template>
  <div class="qa-workspace">
    <!-- 左栏：按政策分组会话导航 -->
    <aside class="qa-sessions-panel">
      <div class="sessions-head">
        <h3>政策问答会话</h3>
        <el-button link type="primary" size="small" :loading="loadingHistory" @click="fetchHistory">
          刷新
        </el-button>
      </div>

      <div class="new-session-box">
        <el-select
          v-model="newSessionPolicyId"
          :loading="loadingPolicies"
          filterable
          size="small"
          placeholder="+ 新建指定政策会话"
          style="width: 100%"
          @change="openNewPolicySession"
        >
          <el-option
            v-for="opt in policyOptions"
            :key="opt.policy_id"
            :label="`${opt.title}${opt.status !== 'active' ? `（${opt.status}）` : ''}`"
            :value="opt.policy_id"
          />
        </el-select>
      </div>

      <div class="session-list">
        <button
          v-for="sess in sessionList"
          :key="sess.key"
          type="button"
          class="session-item"
          :class="{ active: sess.key === activeSessionKey, pinned: sess.policyId === null }"
          @click="switchSession(sess.key)"
        >
          <div class="session-item-top">
            <span class="session-name">{{ sess.title }}</span>
            <el-tag v-if="sess.policyId === null" size="small" effect="plain">置顶</el-tag>
          </div>
          <div class="session-meta">
            <span>{{ sess.count }} 条记录</span>
            <span v-if="sess.lastTime">{{ formatShortTime(sess.lastTime) }}</span>
          </div>
        </button>
      </div>
    </aside>

    <!-- 右栏：多轮流式对话区 -->
    <section class="qa-chat-panel">
      <header class="chat-head">
        <div class="chat-head-left">
          <h2 class="chat-title">{{ activeSession.title }}</h2>
          <p class="chat-sub">
            五类问题分流 · 资格裁决前置拦截 · 原文逐字核验 · 无依据必拒答
          </p>
        </div>

        <div class="profile-chip">
          <template v-if="profileStore.activeProfile">
            <span class="chip-label">当前画像：</span>
            <strong>{{ profileStore.activeProfile.name }}</strong>
            <el-tag
              :type="profileStore.activeProfile.profile_status === 'confirmed' ? 'success' : 'warning'"
              size="small"
              effect="plain"
            >
              {{ profileStore.activeProfile.profile_status === 'confirmed' ? '已确认' : '待确认' }}
            </el-tag>
          </template>
          <el-button v-else link type="primary" @click="router.push('/enterprises')">
            前往建档/激活画像 →
          </el-button>
        </div>
      </header>

      <div ref="chatScrollRef" class="chat-stream">
        <div v-if="!hasAnyTurn" class="empty-guide">
          <el-empty description="当前会话暂无问答记录，可点击下方示例快速开始多轮政策预审问答" />
          <div class="quick-grid">
            <button
              v-for="pq in QUICK_QUESTIONS"
              :key="pq"
              type="button"
              class="quick-chip"
              @click="submitQuestion(pq)"
            >
              {{ pq }}
            </button>
          </div>
        </div>

        <!-- 已落库多轮记录（时间正序） -->
        <template v-for="item in activeMessages" :key="item.id">
          <div class="msg-row msg-user">
            <div class="bubble user-bubble">
              {{ item.question }}
            </div>
          </div>

          <div class="msg-row msg-assistant">
            <div class="bubble assistant-bubble" :class="{ 'is-refused': item.refused }">
              <div class="bubble-meta">
                <el-tag :type="item.refused ? 'danger' : 'success'" effect="dark" size="small">
                  {{ item.refused ? '已拒答' : '已溯源回复' }}
                </el-tag>
                <el-tag type="info" effect="plain" size="small">
                  {{ qTypeLabel(item.question_type) }}
                </el-tag>
                <el-tag v-if="item.refused && item.refusal_reason" type="warning" size="small" effect="plain">
                  {{ refusalLabel(item.refusal_reason) }}
                </el-tag>
                <span v-if="item.latency_ms !== null" class="meta-dim">
                  耗时 {{ item.latency_ms }}ms
                </span>
              </div>

              <div class="answer-body">{{ item.answer }}</div>

              <el-alert
                v-if="!item.refused && item.has_uncertain_semantics"
                type="warning"
                show-icon
                :closable="false"
                class="inline-alert"
                title="提示：本回答中的数字、日期或文号均已在原文片段中字面命中，语义仍建议结合原文人工核对。"
              />

              <div
                v-if="item.refused && item.refusal_reason === 'qualification_judgment_forbidden' && item.policy_id"
                class="guide-action"
              >
                <el-button
                  type="primary"
                  size="small"
                  @click="router.push(`/policies/${encodeURIComponent(item.policy_id)}`)"
                >
                  前往该政策适用条件自评清单 →
                </el-button>
              </div>

              <div v-if="item.citations.length" class="cite-wrap">
                <CitationPanel
                  title="逐字原文引用（点击跳转对应政策详情）"
                  :citations="item.citations"
                  @locate="handleLocate"
                />
              </div>

              <div class="bubble-foot">
                <span class="disclaimer-txt">{{ item.disclaimer }}</span>
                <el-button
                  link
                  type="primary"
                  size="small"
                  :disabled="isStreaming"
                  @click="regenerateFromQuestion(item.question)"
                >
                  重新生成
                </el-button>
              </div>
            </div>
          </div>
        </template>

        <!-- 本地已手动停止或异常中断的未保存气泡 -->
        <template v-for="turn in activeStoppedTurns" :key="turn.localId">
          <div class="msg-row msg-user">
            <div class="bubble user-bubble">{{ turn.question }}</div>
          </div>
          <div class="msg-row msg-assistant">
            <div class="bubble assistant-bubble is-stopped">
              <div class="bubble-meta">
                <el-tag type="warning" size="small" effect="plain">
                  {{ turn.errorText ? '生成中断（未保存）' : '已手动停止生成（未保存）' }}
                </el-tag>
                <el-tag v-if="turn.questionType" type="info" effect="plain" size="small">
                  {{ qTypeLabel(turn.questionType) }}
                </el-tag>
              </div>
              <div v-if="turn.answer" class="answer-body">{{ turn.answer }}</div>
              <div v-if="turn.errorText" class="err-hint">{{ turn.errorText }}</div>
              <div class="bubble-foot">
                <span class="disclaimer-txt">本条回答未完成原文核验，不写入正式留痕记录。</span>
                <div class="foot-actions">
                  <el-button link type="info" size="small" @click="removeStoppedTurn(turn.localId)">
                    清除
                  </el-button>
                  <el-button
                    link
                    type="primary"
                    size="small"
                    :disabled="isStreaming"
                    @click="regenerateFromQuestion(turn.question)"
                  >
                    重新生成
                  </el-button>
                </div>
              </div>
            </div>
          </div>
        </template>

        <!-- 正在实时流式生成的气泡 -->
        <template v-if="activePendingTurn">
          <div class="msg-row msg-user">
            <div class="bubble user-bubble">{{ activePendingTurn.question }}</div>
          </div>
          <div class="msg-row msg-assistant">
            <div class="bubble assistant-bubble is-streaming">
              <div class="bubble-meta">
                <el-tag type="primary" effect="plain" size="small">实时生成中</el-tag>
                <el-tag v-if="activePendingTurn.questionType" type="info" effect="plain" size="small">
                  {{ qTypeLabel(activePendingTurn.questionType) }}
                </el-tag>
              </div>
              <div class="answer-body">
                <template v-if="activePendingTurn.answer">
                  {{ activePendingTurn.answer }}<span class="typing-cursor" />
                </template>
                <span v-else class="thinking-hint">正在检索原文依据并核验引用…</span>
              </div>
            </div>
          </div>
        </template>
      </div>

      <!-- 输入与控制栏 -->
      <footer class="chat-composer">
        <el-input
          v-model="questionText"
          type="textarea"
          :rows="2"
          resize="none"
          placeholder="请输入围绕当前会话政策的问题（Ctrl+Enter 发送）"
          @keydown="handleComposerKeydown"
        />
        <div class="composer-bar">
          <div class="composer-left">
            <span class="context-hint">携带最近</span>
            <el-select v-model="historyTurns" size="small" style="width: 72px" :disabled="isStreaming">
              <el-option label="0 轮" :value="0" />
              <el-option label="1 轮" :value="1" />
              <el-option label="2 轮" :value="2" />
              <el-option label="3 轮" :value="3" />
              <el-option label="4 轮" :value="4" />
              <el-option label="5 轮" :value="5" />
            </el-select>
            <span class="context-hint">有效历史问答作为上下文</span>
          </div>

          <div class="composer-actions">
            <el-button v-if="isStreaming" type="danger" @click="stopStreaming(true)">
              停止生成
            </el-button>
            <el-button v-else type="primary" @click="submitQuestion()">
              发送提问
            </el-button>
          </div>
        </div>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.qa-workspace {
  display: grid;
  grid-template-columns: 276px minmax(0, 1fr);
  gap: 14px;
  height: calc(100vh - 102px);
  min-height: 560px;
}

.qa-sessions-panel {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 12px;
  display: flex;
  flex-direction: column;
  padding: 12px;
  min-height: 0;
}

.sessions-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}

.sessions-head h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 800;
  color: var(--navy);
}

.new-session-box {
  margin-bottom: 10px;
}

.session-list {
  flex: 1;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.session-item {
  width: 100%;
  text-align: left;
  border: 1px solid var(--line);
  background: var(--header-pill-bg);
  border-radius: 8px;
  padding: 9px 10px;
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.session-item:hover {
  border-color: var(--blue);
  background: var(--blue-soft);
}

.session-item.active {
  border-color: var(--blue);
  background: var(--blue-soft);
  box-shadow: var(--shadow-sm);
}

.session-item-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 6px;
}

.session-name {
  font-size: 12.5px;
  font-weight: 700;
  color: var(--navy);
  line-height: 1.35;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.session-meta {
  margin-top: 5px;
  display: flex;
  justify-content: space-between;
  font-size: 11px;
  color: var(--mut);
}

.qa-chat-panel {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 12px;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}

.chat-head {
  padding: 12px 16px;
  border-bottom: 1px solid var(--line);
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
}

.chat-title {
  margin: 0;
  font-size: 16px;
  font-weight: 800;
  color: var(--navy);
}

.chat-sub {
  margin: 3px 0 0;
  font-size: 12px;
  color: var(--mut);
}

.profile-chip {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 8px;
  background: var(--header-pill-bg);
  border: 1px solid var(--line);
  font-size: 12px;
  color: var(--txt-sec);
}

.chip-label {
  color: var(--mut);
}

.chat-stream {
  flex: 1;
  overflow-y: auto;
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 14px;
  background: var(--bg);
}

.empty-guide {
  margin: auto 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
}

.quick-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  max-width: 680px;
  width: 100%;
}

.quick-chip {
  border: 1px solid var(--line);
  background: var(--card);
  color: var(--txt-sec);
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.quick-chip:hover {
  border-color: var(--blue);
  background: var(--blue-soft);
  color: var(--navy);
}

.msg-row {
  display: flex;
}

.msg-user {
  justify-content: flex-end;
}

.msg-assistant {
  justify-content: flex-start;
}

.bubble {
  border-radius: 12px;
  padding: 11px 14px;
  font-size: 13.5px;
  line-height: 1.65;
}

.user-bubble {
  max-width: 72%;
  background: var(--blue);
  color: #ffffff;
  border-bottom-right-radius: 4px;
  white-space: pre-wrap;
}

.assistant-bubble {
  width: 100%;
  max-width: 88%;
  background: var(--card);
  border: 1px solid var(--line);
  border-bottom-left-radius: 4px;
  color: var(--txt);
}

.assistant-bubble.is-refused {
  border-color: var(--red);
  background: color-mix(in srgb, var(--red) 7%, var(--card));
}

.assistant-bubble.is-stopped {
  border-color: var(--orange);
}

.bubble-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 8px;
}

.meta-dim {
  font-size: 11.5px;
  color: var(--mut);
}

.answer-body {
  white-space: pre-wrap;
  word-break: break-word;
}

.thinking-hint {
  color: var(--mut);
  font-size: 13px;
}

.typing-cursor {
  display: inline-block;
  width: 7px;
  height: 14px;
  margin-left: 2px;
  vertical-align: -2px;
  background: var(--blue);
  animation: blink-cursor 0.9s steps(2, start) infinite;
}

@keyframes blink-cursor {
  to {
    opacity: 0;
  }
}

.inline-alert,
.guide-action,
.cite-wrap {
  margin-top: 8px;
}

.err-hint {
  margin-top: 6px;
  font-size: 12.5px;
  color: var(--red);
}

.bubble-foot {
  margin-top: 8px;
  padding-top: 6px;
  border-top: 1px solid var(--line);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.disclaimer-txt {
  font-size: 11.5px;
  color: var(--mut);
}

.foot-actions {
  display: flex;
  gap: 8px;
}

.chat-composer {
  padding: 12px 16px;
  border-top: 1px solid var(--line);
  background: var(--card);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.composer-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.composer-left {
  display: flex;
  align-items: center;
  gap: 6px;
}

.context-hint {
  font-size: 12px;
  color: var(--mut);
}

@media (max-width: 960px) {
  .qa-workspace {
    grid-template-columns: 1fr;
    height: auto;
  }
  .quick-grid {
    grid-template-columns: 1fr;
  }
  .user-bubble,
  .assistant-bubble {
    max-width: 100%;
  }
}
</style>
