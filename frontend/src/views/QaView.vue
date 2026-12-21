<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { qaApi } from '@/api'
import type { CitationItem, QaAttachmentItem, QaPolicyOption, QaRecordItem } from '@/api/types'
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
  attachments: QaAttachmentItem[]
  streaming: boolean
  stopped: boolean
  refused: boolean
  refusalReason: string | null
  errorText: string | null
  createdAt: string
}

interface RegenerateState {
  recordId: number
  sessionKey: string
  questionType: string | null
  answer: string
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
const uploadingAttachments = ref(false)
const clearingSession = ref(false)
const policyOptions = ref<QaPolicyOption[]>([])
const newSessionPolicyId = ref<string>('')
const extraPolicySessions = ref<string[]>([])
const historyItems = ref<QaRecordItem[]>([])
const pendingAttachments = ref<QaAttachmentItem[]>([])
const activeSessionKey = ref<string>(GLOBAL_SESSION_KEY)
const questionText = ref('')
const fileInputRef = ref<HTMLInputElement | null>(null)

const isStreaming = ref(false)
const activeLocalTurn = ref<LocalTurn | null>(null)
const regeneratingState = ref<RegenerateState | null>(null)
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
  greeting_guide: '日常问候与使用引导',
  qualification_analysis: '适用条件对照分析',
  qualification_blocked: '适用条件说明',
  general_policy_qa: '政策通用咨询',
  policy_fact: '政策事实',
  policy_understanding: '政策理解',
  version_comparison: '新旧版本比较',
  profile_relation: '与地区和行业的关系',
  next_action: '下一步动作',
}

function qTypeLabel(t: string | null): string {
  return (t && QUESTION_TYPE_LABELS[t]) || '政策问答'
}

function formatShortTime(iso: string | null): string {
  if (!iso) return ''
  return iso.replace('T', ' ').slice(5, 16)
}

function formatFileSize(bytes: number): string {
  if (!bytes || bytes < 1024) return `${bytes || 0} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function selfCheckTargetPolicyId(item: QaRecordItem): string | null {
  if (item.policy_id) return item.policy_id
  const cited = item.citations.find((c) => Boolean(c.policy_id))
  return cited?.policy_id || null
}

function shouldShowSelfCheckLink(item: QaRecordItem): boolean {
  return (
    (item.question_type === 'qualification_analysis' ||
      item.question_type === 'qualification_blocked') &&
    Boolean(selfCheckTargetPolicyId(item))
  )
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

  const grouped = new Map<
    string,
    { title: string; count: number; lastTime: string | null; status?: string }
  >()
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

const activeSession = computed<SessionSummary>(
  () => sessionList.value.find((s) => s.key === activeSessionKey.value) || sessionList.value[0],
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

const canClearSession = computed(
  () =>
    !isStreaming.value &&
    !clearingSession.value &&
    (activeMessages.value.length > 0 ||
      activeStoppedTurns.value.length > 0 ||
      pendingAttachments.value.length > 0),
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
  if (regeneratingState.value) {
    regeneratingState.value = null
    isStreaming.value = false
    if (preservePartial) {
      ElMessage.info('已停止重新生成，原问答记录已保留')
    }
    return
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
  void fetchPendingAttachments()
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

async function fetchPendingAttachments(): Promise<void> {
  const targetPid = activePolicyId.value
  try {
    const rows = await qaApi.listAttachments(targetPid)
    if (activePolicyId.value === targetPid) {
      pendingAttachments.value = rows || []
    }
  } catch {
    if (activePolicyId.value === targetPid) {
      pendingAttachments.value = []
    }
  }
}

function triggerFilePicker(): void {
  if (uploadingAttachments.value || isStreaming.value) return
  fileInputRef.value?.click()
}

async function handleFileInputChange(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement
  const files = input.files ? Array.from(input.files) : []
  input.value = ''
  if (!files.length) return

  uploadingAttachments.value = true
  try {
    const uploaded = await qaApi.uploadAttachments(files, activePolicyId.value)
    pendingAttachments.value = [...pendingAttachments.value, ...uploaded]
    ElMessage.success(`已添加 ${uploaded.length} 份补充材料`)
  } catch (err: unknown) {
    const msg = err instanceof Error ? err.message : '补充材料上传解析失败，请检查文件格式'
    ElMessage.warning(msg)
  } finally {
    uploadingAttachments.value = false
  }
}

async function handleRemoveAttachment(attachmentId: number): Promise<void> {
  try {
    await qaApi.deleteAttachment(attachmentId)
    pendingAttachments.value = pendingAttachments.value.filter((a) => a.id !== attachmentId)
  } catch (err: unknown) {
    const msg = err instanceof Error ? err.message : '移除附件失败'
    ElMessage.warning(msg)
  }
}

async function handleDeleteRecord(recordId: number): Promise<void> {
  if (isStreaming.value) return
  try {
    await qaApi.deleteRecord(recordId)
    historyItems.value = historyItems.value.filter((it) => it.id !== recordId)
    ElMessage.success('已撤回并删除该条问答记录')
  } catch (err: unknown) {
    const msg = err instanceof Error ? err.message : '删除问答记录失败'
    ElMessage.warning(msg)
  }
}

async function handleClearSession(): Promise<void> {
  if (!canClearSession.value) return
  clearingSession.value = true
  const pid = activePolicyId.value
  const sessKey = activeSessionKey.value
  try {
    await qaApi.clearSession(pid)
    historyItems.value = historyItems.value.filter((it) =>
      pid === null ? Boolean(it.policy_id) : it.policy_id !== pid,
    )
    stoppedTurns.value = stoppedTurns.value.filter((t) => t.sessionKey !== sessKey)
    pendingAttachments.value = []
    ElMessage.success('已清空当前会话的对话记录与待发送附件')
  } catch (err: unknown) {
    const msg = err instanceof Error ? err.message : '清空当前会话失败'
    ElMessage.warning(msg)
  } finally {
    clearingSession.value = false
  }
}

function submitQuestion(preset?: string, isFromStopped = false): void {
  const q = (preset !== undefined ? preset : questionText.value).trim()
  if (!q) {
    ElMessage.warning('请输入问题后再发送')
    return
  }
  if (isStreaming.value) {
    stopStreaming(true)
  }

  if (preset === undefined && !isFromStopped) {
    questionText.value = ''
  }

  const sessKey = activeSessionKey.value
  const pid = activePolicyId.value
  const attachedSnapshot = isFromStopped ? [] : [...pendingAttachments.value]
  const attachmentIds = attachedSnapshot.map((a) => a.id)

  const turn: LocalTurn = {
    localId: `local-${++seqCounter}`,
    sessionKey: sessKey,
    policyId: pid,
    question: q,
    answer: '',
    questionType: null,
    policyTitle: activeSession.value.policyId ? activeSession.value.title : null,
    attachments: attachedSnapshot,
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
      attachment_ids: attachmentIds,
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
        if (attachmentIds.length > 0) {
          pendingAttachments.value = pendingAttachments.value.filter(
            (a) => !attachmentIds.includes(a.id),
          )
        }
        void fetchPendingAttachments()
        scrollToBottom()
      },
      onError: (err) => {
        abortCurrentStream = null
        isStreaming.value = false
        const cur = activeLocalTurn.value
        let friendly = err.message || '回答生成失败，请稍后重试'
        if (err.code === 'llm_not_configured' || err.code === 'strict_inner_policy_blocked') {
          friendly = '当前内网生成服务尚未完成配置，暂无法生成问答回复。'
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

function regenerateRecordInPlace(item: QaRecordItem): void {
  if (isStreaming.value) {
    stopStreaming(true)
  }
  const sessKey = activeSessionKey.value
  regeneratingState.value = {
    recordId: item.id,
    sessionKey: sessKey,
    questionType: item.question_type,
    answer: '',
  }
  isStreaming.value = true

  abortCurrentStream = qaApi.askStream(
    {
      question: item.question,
      policy_id: item.policy_id,
      replace_record_id: item.id,
    },
    {
      onMeta: (meta) => {
        if (!regeneratingState.value || regeneratingState.value.recordId !== item.id) return
        regeneratingState.value.questionType = meta.question_type
      },
      onDelta: (delta) => {
        if (!regeneratingState.value || regeneratingState.value.recordId !== item.id) return
        if (delta.text) {
          regeneratingState.value.answer += delta.text
        }
      },
      onDone: (updatedRecord) => {
        abortCurrentStream = null
        isStreaming.value = false
        regeneratingState.value = null
        historyItems.value = historyItems.value.map((it) =>
          it.id === updatedRecord.id ? updatedRecord : it,
        )
        ElMessage.success('已原地重新生成回答')
      },
      onError: (err) => {
        abortCurrentStream = null
        isStreaming.value = false
        regeneratingState.value = null
        let friendly = err.message || '重新生成失败，已保留原回答'
        if (err.code === 'llm_not_configured' || err.code === 'strict_inner_policy_blocked') {
          friendly = '当前内网生成服务尚未完成配置，已保留原回答。'
        }
        ElMessage.warning(friendly)
      },
    },
  )
}

function regenerateFromStopped(turn: LocalTurn): void {
  removeStoppedTurn(turn.localId)
  submitQuestion(turn.question, true)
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
  void fetchPendingAttachments()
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
            多轮上下文延续 · 多文件补充材料沙盒 · 原文逐字核验 · 适用条件对照引导
          </p>
        </div>

        <div class="chat-head-right">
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

          <el-popconfirm
            title="确认清空当前会话的所有对话记录及待发送附件吗？"
            confirm-button-text="确认清空"
            cancel-button-text="取消"
            @confirm="handleClearSession"
          >
            <template #reference>
              <el-button
                size="small"
                plain
                :loading="clearingSession"
                :disabled="!canClearSession"
              >
                清空对话
              </el-button>
            </template>
          </el-popconfirm>
        </div>
      </header>

      <div ref="chatScrollRef" class="chat-stream">
        <div v-if="!hasAnyTurn" class="empty-guide">
          <el-empty description="当前会话暂无问答记录，可直接提问、上传补充材料或点击下方示例开始对话" />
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
              <div>{{ item.question }}</div>
              <div v-if="item.attachments && item.attachments.length" class="user-att-list">
                <span
                  v-for="att in item.attachments"
                  :key="`${item.id}-${att.filename}-${att.file_size}`"
                  class="user-att-chip"
                >
                  {{ att.filename }}（{{ formatFileSize(att.file_size) }}）
                </span>
              </div>
            </div>
          </div>

          <div class="msg-row msg-assistant">
            <div
              v-if="regeneratingState && regeneratingState.recordId === item.id"
              class="bubble assistant-bubble is-streaming"
            >
              <div class="bubble-meta">
                <el-tag type="primary" effect="plain" size="small">原地重新生成中</el-tag>
                <el-tag v-if="regeneratingState.questionType" type="info" effect="plain" size="small">
                  {{ qTypeLabel(regeneratingState.questionType) }}
                </el-tag>
              </div>
              <div class="answer-body">
                <template v-if="regeneratingState.answer">
                  {{ regeneratingState.answer }}<span class="typing-cursor" />
                </template>
                <span v-else class="thinking-hint">正在重新检索依据并生成回答…</span>
              </div>
            </div>

            <div v-else class="bubble assistant-bubble">
              <div class="bubble-meta">
                <el-tag
                  v-if="item.citations.length > 0"
                  type="success"
                  effect="plain"
                  size="small"
                >
                  已核验原文引文
                </el-tag>
                <el-tag
                  v-else-if="item.question_type === 'greeting_guide'"
                  type="info"
                  effect="plain"
                  size="small"
                >
                  智能引导
                </el-tag>
                <el-tag v-else type="info" effect="plain" size="small">
                  综合答复
                </el-tag>
                <el-tag type="info" effect="plain" size="small">
                  {{ qTypeLabel(item.question_type) }}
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
                v-if="!item.refused && item.citations.length === 0 && item.question_type !== 'greeting_guide'"
                class="neutral-note"
              >
                提示：本条回答未附带经逐字核验的政策库引文，正式申报决策请结合官方政策原文与最新通知核实。
              </div>

              <div v-if="shouldShowSelfCheckLink(item)" class="guide-action">
                <el-button
                  type="primary"
                  size="small"
                  plain
                  @click="router.push(`/policies/${encodeURIComponent(selfCheckTargetPolicyId(item)!)}`)"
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
                <div class="foot-actions">
                  <el-button
                    link
                    type="primary"
                    size="small"
                    :disabled="isStreaming"
                    @click="regenerateRecordInPlace(item)"
                  >
                    重新生成
                  </el-button>
                  <el-popconfirm
                    title="确认撤回并删除该条问答记录及关联附件吗？"
                    confirm-button-text="确认删除"
                    cancel-button-text="取消"
                    @confirm="handleDeleteRecord(item.id)"
                  >
                    <template #reference>
                      <el-button link type="info" size="small" :disabled="isStreaming">
                        撤回/删除
                      </el-button>
                    </template>
                  </el-popconfirm>
                </div>
              </div>
            </div>
          </div>
        </template>

        <!-- 本地已手动停止或异常中断的未保存气泡 -->
        <template v-for="turn in activeStoppedTurns" :key="turn.localId">
          <div class="msg-row msg-user">
            <div class="bubble user-bubble">
              <div>{{ turn.question }}</div>
              <div v-if="turn.attachments.length" class="user-att-list">
                <span v-for="att in turn.attachments" :key="att.id" class="user-att-chip">
                  {{ att.filename }}（{{ formatFileSize(att.file_size) }}）
                </span>
              </div>
            </div>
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
                <span class="disclaimer-txt">本条回答未完成，不写入正式留痕记录。</span>
                <div class="foot-actions">
                  <el-button link type="info" size="small" @click="removeStoppedTurn(turn.localId)">
                    清除
                  </el-button>
                  <el-button
                    link
                    type="primary"
                    size="small"
                    :disabled="isStreaming"
                    @click="regenerateFromStopped(turn)"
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
            <div class="bubble user-bubble">
              <div>{{ activePendingTurn.question }}</div>
              <div v-if="activePendingTurn.attachments.length" class="user-att-list">
                <span v-for="att in activePendingTurn.attachments" :key="att.id" class="user-att-chip">
                  {{ att.filename }}（{{ formatFileSize(att.file_size) }}）
                </span>
              </div>
            </div>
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
                <span v-else class="thinking-hint">正在检索原文依据并组织回复…</span>
              </div>
            </div>
          </div>
        </template>
      </div>

      <!-- 输入与多附件托盘控制栏 -->
      <footer class="chat-composer">
        <div v-if="pendingAttachments.length || uploadingAttachments" class="att-tray">
          <span v-if="uploadingAttachments" class="att-status-hint">正在解析补充材料…</span>
          <span v-for="att in pendingAttachments" :key="att.id" class="att-chip">
            <span class="att-chip-name">{{ att.filename }}</span>
            <span class="att-chip-meta">
              {{ formatFileSize(att.file_size) }} · {{ att.char_count }} 字
            </span>
            <button
              type="button"
              class="att-chip-remove"
              title="移除附件"
              :disabled="isStreaming"
              @click="handleRemoveAttachment(att.id)"
            >
              ×
            </button>
          </span>
        </div>

        <input
          ref="fileInputRef"
          type="file"
          multiple
          accept=".pdf,.docx,.txt,.md,.png,.jpg,.jpeg"
          class="hidden-file-input"
          @change="handleFileInputChange"
        />

        <el-input
          v-model="questionText"
          type="textarea"
          :rows="2"
          resize="none"
          placeholder="请输入政策相关问题，或上传补充材料后结合提问（Ctrl+Enter 发送）"
          @keydown="handleComposerKeydown"
        />

        <div class="composer-bar">
          <div class="composer-left">
            <el-button
              size="small"
              plain
              :loading="uploadingAttachments"
              :disabled="isStreaming"
              @click="triggerFilePicker"
            >
              + 添加补充材料
            </el-button>
            <span class="context-hint">自动延续当前会话有效上下文（支持 PDF/DOCX/TXT/MD/图片）</span>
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

.chat-head-right {
  display: flex;
  align-items: center;
  gap: 8px;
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

.user-att-list {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.user-att-chip {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.18);
  font-size: 11.5px;
  line-height: 1.4;
}

.assistant-bubble {
  width: 100%;
  max-width: 88%;
  background: var(--card);
  border: 1px solid var(--line);
  border-bottom-left-radius: 4px;
  color: var(--txt);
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

.neutral-note {
  margin-top: 8px;
  padding: 7px 10px;
  border-radius: 8px;
  background: var(--header-pill-bg);
  border: 1px solid var(--line);
  font-size: 12px;
  color: var(--txt-sec);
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
  color: var(--orange);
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
  align-items: center;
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

.att-tray {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border-radius: 8px;
  background: var(--bg);
  border: 1px dashed var(--line);
}

.att-status-hint {
  font-size: 12px;
  color: var(--mut);
}

.att-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  padding: 3px 8px;
  border-radius: 999px;
  background: var(--card);
  border: 1px solid var(--line);
  font-size: 12px;
  color: var(--txt);
}

.att-chip-name {
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 600;
}

.att-chip-meta {
  font-size: 11px;
  color: var(--mut);
}

.att-chip-remove {
  border: none;
  background: transparent;
  color: var(--mut);
  cursor: pointer;
  font-size: 14px;
  line-height: 1;
  padding: 0 2px;
}

.att-chip-remove:hover:not(:disabled) {
  color: var(--navy);
}

.hidden-file-input {
  display: none;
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
  gap: 10px;
  flex-wrap: wrap;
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
