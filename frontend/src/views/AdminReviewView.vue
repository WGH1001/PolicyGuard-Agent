<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { policyApi, reviewApi } from '@/api'
import { cleanPolicyTitle } from '@/utils/policyTitle'
import type {
  InterpretationErrorItem,
  PolicyClauseItem,
  ReviewTaskDetail,
  ReviewTaskSummary,
} from '@/api/types'

interface EditableCitation {
  clause_id: string
  char_start: number
  char_end: number
  quote: string
}

interface EditableSection {
  section: string
  content: string
  citations: EditableCitation[]
}

const FIXED_SECTIONS = [
  '一句话结论',
  '谁可能受影响',
  '关键条件与时间',
  '下一步建议',
  '原文出处',
] as const

const SOFT_ERROR_CODES = new Set(['fact_semantics_uncertain'])

const ERROR_LABELS: Record<string, string> = {
  invalid_payload: '提交内容格式不合法',
  policy_not_found: '对应政策不存在',
  profile_not_found: '企业画像不存在或无权访问',
  section_missing: '五段式结构缺少必填段落',
  section_duplicate: '五段式结构存在重复段落',
  invalid_section: '存在未授权的段落名称',
  invalid_content: '段落正文不能为空',
  citations_empty: '段落缺少原文引用依据',
  invalid_citation: '引用项缺少必需字段或格式异常',
  clause_not_found: '引用的原文条款不存在',
  cross_policy_clause: '引用的条款不属于当前政策',
  source_changed: '源文件缺失、校验值变化或重抽文本不一致',
  invalid_range: '引用字符起止位置越界或非整数',
  outside_clause: '引用字符范围超出所属条款边界',
  quote_mismatch: '与原文切片不逐字一致',
  status_marker_missing: '非现行政策缺少状态警示标记',
  fact_not_found: '数字、日期或文号未在引文或元数据中找到',
  fact_semantics_uncertain: '事实出现在非逐字解释句中，建议结合原文核对语义',
}

const ERROR_SHORT_TAGS: Record<string, string> = {
  quote_mismatch: '引文偏差',
  fact_not_found: '出处缺失',
  citations_empty: '缺少引用',
  invalid_range: '范围越界',
  outside_clause: '范围越界',
  clause_not_found: '条款缺失',
  cross_policy_clause: '跨政策引用',
  source_changed: '原文已变',
  status_marker_missing: '缺状态标',
  fact_semantics_uncertain: '语义待核',
}

const CITATION_HARD_CODES = new Set([
  'quote_mismatch',
  'invalid_range',
  'outside_clause',
  'clause_not_found',
  'cross_policy_clause',
  'invalid_citation',
  'source_changed',
])

const route = useRoute()
const router = useRouter()

const loading = ref(false)
const list = ref<ReviewTaskSummary[]>([])
const pendingCount = ref(0)
const filterStatus = ref<string>('')
const keyword = ref('')

const dialogVisible = ref(false)
const loadingDetail = ref(false)
const submitting = ref(false)
const regenerating = ref(false)
const activeDetail = ref<ReviewTaskDetail | null>(null)
const decisionNote = ref('')
const editableSections = ref<EditableSection[]>([])
const reviseErrors = ref<InterpretationErrorItem[]>([])
const highlightedSectionIdx = ref<number | null>(null)
let highlightTimer: ReturnType<typeof setTimeout> | null = null

function statusTagType(status?: string | null): 'warning' | 'success' | 'danger' | 'info' {
  if (status === 'pending') return 'warning'
  if (status === 'needs_revision') return 'info'
  if (status === 'approved') return 'success'
  if (status === 'rejected') return 'danger'
  return 'info'
}

function statusLabel(status?: string | null): string {
  if (status === 'pending') return '待审核'
  if (status === 'needs_revision') return '需修改'
  if (status === 'approved') return '已通过'
  if (status === 'rejected') return '已驳回'
  return status || '未知'
}

function actionLabel(action?: string | null): string {
  if (action === 'approve') return '通过发布'
  if (action === 'reject') return '驳回'
  if (action === 'request_revision') return '退回修改'
  if (action === 'revise') return '保存修改并重检'
  if (action === 'auto_resolved_by_regenerate') return '重新生成自动收口'
  return action || '操作'
}

function formatReadableTime(iso?: string | null): string {
  if (!iso) return '—'
  const clean = String(iso).trim()
  const match = clean.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/)
  if (match) {
    return `${match[1]} ${match[2]}`
  }
  const dt = new Date(clean)
  if (!Number.isNaN(dt.getTime())) {
    const pad = (n: number) => String(n).padStart(2, '0')
    return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`
  }
  return clean.slice(0, 16)
}

function isSoftError(err: InterpretationErrorItem): boolean {
  return SOFT_ERROR_CODES.has(err.code)
}

function shortErrorTag(err: InterpretationErrorItem): string {
  return ERROR_SHORT_TAGS[err.code] || '待修正'
}

function errorLabel(err: InterpretationErrorItem): string {
  return ERROR_LABELS[err.code] || err.message || '需核查并修正'
}

function clauseDisplayLabel(cl: PolicyClauseItem): string {
  if (cl.clause_no && cl.clause_no.trim()) return cl.clause_no.trim()
  return `原文段 ${cl.seq}`
}

function clauseOptionLabel(cl: PolicyClauseItem): string {
  const head = clauseDisplayLabel(cl)
  const cleanText = (cl.text || '').replace(/\s+/g, ' ').trim()
  const preview = cleanText.length > 36 ? `${cleanText.slice(0, 36)}…` : cleanText
  return `${head} · ${preview}`
}

function buildEditableSections(detail: ReviewTaskDetail): EditableSection[] {
  const rawSummary = detail.summary as { sections?: unknown } | undefined
  const rawList = Array.isArray(rawSummary?.sections) ? rawSummary.sections : []
  const byName = new Map<string, { content: string; citations: EditableCitation[] }>()

  for (const item of rawList) {
    if (!item || typeof item !== 'object') continue
    const rec = item as Record<string, unknown>
    const secName = typeof rec.section === 'string' ? rec.section.trim() : ''
    if (!secName) continue
    const content = typeof rec.content === 'string' ? rec.content : ''
    const rawCites = Array.isArray(rec.citations) ? rec.citations : []
    const citations: EditableCitation[] = rawCites
      .filter((c): c is Record<string, unknown> => Boolean(c && typeof c === 'object'))
      .map((c) => ({
        clause_id: typeof c.clause_id === 'string' ? c.clause_id : '',
        char_start: Number.isInteger(c.char_start) ? Number(c.char_start) : 0,
        char_end: Number.isInteger(c.char_end) ? Number(c.char_end) : 0,
        quote: typeof c.quote === 'string' ? c.quote : '',
      }))
    byName.set(secName, { content, citations })
  }

  return FIXED_SECTIONS.map((name) => {
    const found = byName.get(name)
    return {
      section: name,
      content: found?.content || '',
      citations: found ? found.citations.map((c) => ({ ...c })) : [],
    }
  })
}

const filteredItems = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return list.value
  return list.value.filter(
    (it) =>
      (it.policy_title || '').toLowerCase().includes(kw) ||
      (it.review_code || '').toLowerCase().includes(kw) ||
      `#${it.id}`.includes(kw),
  )
})

const isTerminal = computed(() => {
  const st = activeDetail.value?.status
  return st === 'approved' || st === 'rejected'
})

const activeErrors = computed<InterpretationErrorItem[]>(() => {
  if (reviseErrors.value.length > 0) return reviseErrors.value
  return activeDetail.value?.errors || []
})

const hasActiveHardErrors = computed(() => {
  if (reviseErrors.value.length > 0) {
    return reviseErrors.value.some((e) => !isSoftError(e))
  }
  return Boolean(activeDetail.value?.has_hard_errors)
})

const clauseMap = computed(() => {
  const map = new Map<string, PolicyClauseItem>()
  for (const cl of activeDetail.value?.clauses || []) {
    map.set(cl.clause_id, cl)
  }
  return map
})

const clauseOptions = computed<PolicyClauseItem[]>(() => activeDetail.value?.clauses || [])

function findClauseById(clauseId: string): PolicyClauseItem | undefined {
  return clauseMap.value.get(clauseId)
}

function sectionErrors(sectionName: string): InterpretationErrorItem[] {
  return activeErrors.value.filter((e) => e.section === sectionName)
}

function sectionHardErrors(sectionName: string): InterpretationErrorItem[] {
  return sectionErrors(sectionName).filter((e) => !isSoftError(e))
}

function sectionSoftErrors(sectionName: string): InterpretationErrorItem[] {
  return sectionErrors(sectionName).filter((e) => isSoftError(e))
}

function sectionNeedsStatusMarker(sectionName: string): boolean {
  return sectionErrors(sectionName).some((e) => e.code === 'status_marker_missing')
}

function citationHardError(sectionName: string, citationIdx: number): InterpretationErrorItem | undefined {
  return activeErrors.value.find(
    (e) =>
      e.section === sectionName &&
      e.citation_index === citationIdx &&
      CITATION_HARD_CODES.has(e.code),
  )
}

function alignCitationToClause(cite: EditableCitation): void {
  const cl = findClauseById(cite.clause_id)
  if (!cl) {
    ElMessage.warning('未找到关联原文条款，请先从下方下拉框选择对应政策条款')
    return
  }
  cite.quote = cl.text
  cite.char_start = cl.char_start
  cite.char_end = cl.char_end
  ElMessage.success(`已将引文一键对齐至「${clauseDisplayLabel(cl)}」原文切片`)
}

function selectClauseForCitation(sec: EditableSection, cIdx: number, clauseId: string): void {
  const cl = findClauseById(clauseId)
  const cite = sec.citations[cIdx]
  if (!cl || !cite) return
  cite.clause_id = cl.clause_id
  cite.quote = cl.text
  cite.char_start = cl.char_start
  cite.char_end = cl.char_end
}

function addCitationToSection(sec: EditableSection): void {
  const firstClause = clauseOptions.value[0]
  if (!firstClause) {
    ElMessage.warning('当前政策暂无可关联的原文条款')
    return
  }
  sec.citations.push({
    clause_id: firstClause.clause_id,
    char_start: firstClause.char_start,
    char_end: firstClause.char_end,
    quote: firstClause.text,
  })
}

function removeCitationFromSection(sec: EditableSection, cIdx: number): void {
  if (sec.citations.length <= 1) {
    ElMessage.warning('每段至少需保留 1 条原文引文依据')
    return
  }
  sec.citations.splice(cIdx, 1)
}

function insertStatusMarker(sec: EditableSection): void {
  const st = activeDetail.value?.policy_status
  if (!st || st === 'active') return
  const marker = `[状态:${st}]`
  if (!sec.content.includes(marker)) {
    sec.content = `${marker} ${sec.content}`.trim()
  }
}

async function scrollToErrorSection(err: InterpretationErrorItem): Promise<void> {
  if (typeof err.section !== 'string') return
  const idx = editableSections.value.findIndex((s) => s.section === err.section)
  if (idx < 0) return
  highlightedSectionIdx.value = idx
  if (highlightTimer) clearTimeout(highlightTimer)
  highlightTimer = setTimeout(() => {
    highlightedSectionIdx.value = null
  }, 2200)
  await nextTick()
  const el = document.getElementById(`rev-sec-${idx}`)
  if (el) {
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }
}

async function fetchList(): Promise<void> {
  loading.value = true
  try {
    const res = await reviewApi.list({
      status: filterStatus.value || undefined,
    })
    list.value = res.items
    pendingCount.value = res.pending_count
  } catch (err: unknown) {
    const msg = (err as { message?: string })?.message || '加载复核队列失败'
    ElMessage.error(msg)
  } finally {
    loading.value = false
  }
}

async function openDetail(row: ReviewTaskSummary): Promise<void> {
  dialogVisible.value = true
  loadingDetail.value = true
  activeDetail.value = null
  decisionNote.value = ''
  reviseErrors.value = []
  editableSections.value = []
  try {
    const detail = await reviewApi.detail(row.review_code || row.id)
    activeDetail.value = detail
    editableSections.value = buildEditableSections(detail)
  } catch (err: unknown) {
    const msg = (err as { message?: string })?.message || '加载复核详情失败'
    ElMessage.error(msg)
    dialogVisible.value = false
  } finally {
    loadingDetail.value = false
  }
}

function buildRevisedPayload(): Record<string, unknown> {
  return {
    sections: editableSections.value.map((sec) => ({
      section: sec.section,
      content: sec.content.trim(),
      citations: sec.citations.map((c) => {
        const cl = findClauseById(c.clause_id)
        let start = Number.isInteger(c.char_start) ? c.char_start : 0
        let end = Number.isInteger(c.char_end) ? c.char_end : 0
        const quote = c.quote
        // 若用户在所选条款正文内截选子串，自动重新对齐精确偏移
        if (cl && quote) {
          const rel = cl.text.indexOf(quote)
          if (rel >= 0) {
            start = cl.char_start + rel
            end = start + quote.length
          }
        }
        return {
          clause_id: c.clause_id,
          char_start: start,
          char_end: end,
          quote,
        }
      }),
    })),
  }
}

async function handleDecision(action: 'approve' | 'reject' | 'request_revision' | 'revise'): Promise<void> {
  if (!activeDetail.value || submitting.value || regenerating.value) return
  let revisedPayload: Record<string, unknown> | undefined
  if (action === 'revise') {
    revisedPayload = buildRevisedPayload()
  }

  submitting.value = true
  reviseErrors.value = []
  try {
    const res = await reviewApi.decide(activeDetail.value.review_code || activeDetail.value.id, {
      action,
      note: decisionNote.value.trim() || null,
      revised_payload: revisedPayload,
    })
    activeDetail.value = res.review
    editableSections.value = buildEditableSections(res.review)
    ElMessage.success(action === 'revise' ? '修改已通过引用校验并正式发布' : '复核操作已记录')
    await fetchList()
  } catch (err: unknown) {
    const anyErr = err as {
      response?: { status?: number; data?: { detail?: { code?: string; message?: string; errors?: InterpretationErrorItem[] } } }
      message?: string
    }
    const detail = anyErr?.response?.data?.detail
    if (detail?.code === 'citation_gate_failed' && Array.isArray(detail.errors)) {
      reviseErrors.value = detail.errors
      ElMessage.warning('仍存在未通过的引用硬错误，请按上方问题清单对齐原文后重试')
      await fetchList()
      if (activeDetail.value) {
        const refreshed = await reviewApi.detail(activeDetail.value.review_code || activeDetail.value.id)
        activeDetail.value = refreshed
        editableSections.value = buildEditableSections(refreshed)
      }
    } else if (detail?.message) {
      ElMessage.error(detail.message)
    } else {
      ElMessage.error(anyErr?.message || '复核操作失败')
    }
  } finally {
    submitting.value = false
  }
}

async function handleRegenerate(): Promise<void> {
  if (!activeDetail.value?.policy_id || submitting.value || regenerating.value) return
  regenerating.value = true
  reviseErrors.value = []
  try {
    const res = await policyApi.generateInterpretation(activeDetail.value.policy_id)
    await fetchList()
    if (res.status === 'published') {
      ElMessage.success('AI 已重新生成解读并通过硬校验自动发布，旧待审单已同步收口')
      const refreshed = await reviewApi.detail(activeDetail.value.review_code || activeDetail.value.id)
      activeDetail.value = refreshed
      editableSections.value = buildEditableSections(refreshed)
    } else {
      ElMessage.warning('AI 已重新生成解读，但仍存在需修正的引文问题，已刷新最新草稿')
      const targetKey = res.review_code || activeDetail.value.review_code || activeDetail.value.id
      const refreshed = await reviewApi.detail(targetKey)
      activeDetail.value = refreshed
      editableSections.value = buildEditableSections(refreshed)
    }
  } catch (err: unknown) {
    const anyErr = err as {
      response?: { data?: { detail?: { message?: string } | string } }
      message?: string
    }
    const detail = anyErr?.response?.data?.detail
    const msg =
      (typeof detail === 'object' && detail?.message) ||
      (typeof detail === 'string' && detail) ||
      anyErr?.message ||
      'AI 重新生成解读失败'
    ElMessage.error(msg)
  } finally {
    regenerating.value = false
  }
}

async function focusReviewFromRoute(): Promise<void> {
  const qReviewId = typeof route.query.review_id === 'string' ? route.query.review_id.trim() : ''
  const qPolicyId = typeof route.query.policy_id === 'string' ? route.query.policy_id.trim() : ''
  if (!qReviewId && !qPolicyId) return

  const findMatch = (): ReviewTaskSummary | undefined => {
    if (qReviewId) {
      const exact = list.value.find((it) => it.review_code === qReviewId)
      if (exact) return exact
    }
    if (qPolicyId) {
      return list.value.find((it) => it.policy_id === qPolicyId)
    }
    return undefined
  }

  let matched = findMatch()
  if (!matched && filterStatus.value) {
    filterStatus.value = ''
    await fetchList()
    matched = findMatch()
  }
  if (matched) {
    keyword.value = matched.policy_title || qReviewId || ''
    await openDetail(matched)
  } else if (qReviewId) {
    keyword.value = qReviewId
  }
}

function goPolicyDetail(policyId: string): void {
  dialogVisible.value = false
  void router.push(`/policies/${encodeURIComponent(policyId)}`)
}

watch(
  () => [route.query.review_id, route.query.policy_id] as const,
  ([rid, pid]) => {
    if (rid || pid) {
      void focusReviewFromRoute()
    }
  },
)

onMounted(async () => {
  await fetchList()
  await focusReviewFromRoute()
})
</script>

<template>
  <div class="review-page">
    <el-card shadow="never" class="toolbar-card">
      <div class="toolbar-row">
        <div class="title-group">
          <h2 class="page-title">政策解读人工复核队列</h2>
          <el-tag type="warning" effect="dark" size="small">待审核 {{ pendingCount }} 条</el-tag>
        </div>
        <div class="filter-group">
          <el-select v-model="filterStatus" placeholder="全部状态" clearable style="width: 140px" @change="fetchList">
            <el-option label="待审核" value="pending" />
            <el-option label="需修改" value="needs_revision" />
            <el-option label="已通过" value="approved" />
            <el-option label="已驳回" value="rejected" />
          </el-select>
          <el-input v-model="keyword" placeholder="搜索政策名称或复核单号" clearable style="width: 240px" />
          <el-button @click="fetchList">刷新</el-button>
        </div>
      </div>
    </el-card>

    <el-card shadow="never" class="table-card">
      <el-table v-loading="loading" :data="filteredItems" stripe style="width: 100%">
        <el-table-column label="关联政策" min-width="280">
          <template #default="{ row }">
            <div class="policy-cell">
              <div class="policy-cell-title" :title="cleanPolicyTitle(row.policy_title) || '未命名政策'">
                {{ cleanPolicyTitle(row.policy_title) || '未命名政策' }}
              </div>
              <div class="policy-cell-ref" :title="row.review_code">
                复核单 #{{ row.id }}
              </div>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)" size="small">{{ statusLabel(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="校验风险" width="195">
          <template #default="{ row }">
            <template v-if="row.status === 'approved'">
              <el-tag v-if="row.error_count > 0" type="info" size="small" effect="plain">
                含语义提示（已通过）
              </el-tag>
              <el-tag v-else type="success" size="small" effect="plain">
                已核验通过
              </el-tag>
            </template>
            <template v-else>
              <el-tag v-if="row.has_hard_errors" type="danger" size="small" effect="plain">
                需修正引文（{{ row.error_count }}）
              </el-tag>
              <el-tag v-else-if="row.error_count > 0" type="warning" size="small" effect="plain">
                仅语义待核（可直接通过）
              </el-tag>
              <el-tag v-else type="success" size="small" effect="plain">无异常</el-tag>
            </template>
          </template>
        </el-table-column>
        <el-table-column label="入队时间" width="155">
          <template #default="{ row }">
            <span class="time-cell">{{ formatReadableTime(row.created_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="110" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openDetail(row)">查看复核</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog
      v-model="dialogVisible"
      title="政策解读人工复核与原文对照修正"
      width="980px"
      style="max-width: 94vw"
      destroy-on-close
    >
      <div v-if="loadingDetail" class="loading-box">正在加载复核详情与政策原文条款…</div>
      <div v-else-if="activeDetail" class="detail-body">
        <div class="detail-summary-row">
          <div class="summary-policy-title">
            <strong>{{ cleanPolicyTitle(activeDetail.policy_title) || '未命名政策' }}</strong>
          </div>
          <div class="summary-tags">
            <el-button
              v-if="activeDetail.policy_id"
              link
              type="primary"
              size="small"
              @click="goPolicyDetail(activeDetail.policy_id)"
            >
              查看政策详情 →
            </el-button>
            <el-tag :type="statusTagType(activeDetail.status)" size="small">
              {{ statusLabel(activeDetail.status) }}
            </el-tag>
            <span class="code-text" :title="activeDetail.review_code">
              复核单 #{{ activeDetail.id }}
            </span>
          </div>
        </div>

        <el-alert
          v-if="hasActiveHardErrors && !isTerminal"
          type="error"
          show-icon
          :closable="false"
          class="guard-alert"
          title="当前仍存在必须修正的引文硬错误，暂不可直接「通过」。请对照下方原文使用「一键对齐原文」修正后点击「保存修改并重检」，或直接点击「AI 重新生成解读」。"
        />
        <el-alert
          v-else-if="!hasActiveHardErrors && activeErrors.length > 0 && !isTerminal"
          type="warning"
          show-icon
          :closable="false"
          class="guard-alert"
          title="所有引文硬规则均已通过，仅余语义待核提示；您可以核对后直接点击「通过」发布，或微调文字后「保存修改并重检」。"
        />

        <!-- 中文问题清单（点击定位对应段落） -->
        <div class="sub-block">
          <div class="sub-title">问题核查清单（{{ activeErrors.length }}）</div>
          <div v-if="!activeErrors.length" class="muted">当前无待处理问题</div>
          <ul v-else class="error-list">
            <li
              v-for="(err, idx) in activeErrors"
              :key="idx"
              class="error-item"
              :class="{ clickable: typeof err.section === 'string' }"
              @click="scrollToErrorSection(err)"
            >
              <el-tag :type="isSoftError(err) ? 'warning' : 'danger'" size="small" effect="plain">
                {{ shortErrorTag(err) }}
              </el-tag>
              <span class="err-desc">{{ errorLabel(err) }}</span>
              <span v-if="err.token" class="err-token-pill">涉及内容：{{ err.token }}</span>
              <span v-if="err.section !== null && err.section !== undefined" class="err-meta">
                段落：{{ err.section }}
              </span>
            </li>
          </ul>
        </div>

        <!-- 事实核查摘要 -->
        <div v-if="activeDetail.facts.length" class="sub-block">
          <div class="sub-title">数字 / 日期 / 文号核查摘要（仅校验字面出处）</div>
          <div class="facts-tags">
            <el-tag
              v-for="(f, idx) in activeDetail.facts"
              :key="idx"
              :type="f.literal_found ? 'info' : 'danger'"
              size="small"
              effect="plain"
            >
              {{ f.token }} · {{ f.literal_found ? '已命中原文或元数据' : '未命中来源' }}
            </el-tag>
          </div>
        </div>

        <!-- 五段可视化中文卡片 + 原文并排对照 + 一键对齐 -->
        <div class="sub-block">
          <div class="sub-title">五段式解读可视化编辑与原文对照</div>
          <div class="sections-stack">
            <div
              v-for="(sec, sIdx) in editableSections"
              :id="`rev-sec-${sIdx}`"
              :key="sec.section"
              class="sec-card"
              :class="{
                'has-hard': sectionHardErrors(sec.section).length > 0,
                'is-flash': highlightedSectionIdx === sIdx,
              }"
            >
              <div class="sec-card-head">
                <div class="sec-card-title-group">
                  <span class="sec-index">{{ sIdx + 1 }}</span>
                  <span class="sec-name">{{ sec.section }}</span>
                  <el-tag
                    v-if="sectionHardErrors(sec.section).length > 0"
                    type="danger"
                    size="small"
                    effect="plain"
                  >
                    需修正 {{ sectionHardErrors(sec.section).length }} 处
                  </el-tag>
                  <el-tag
                    v-if="sectionSoftErrors(sec.section).length > 0"
                    type="warning"
                    size="small"
                    effect="plain"
                  >
                    语义待核 {{ sectionSoftErrors(sec.section).length }} 处
                  </el-tag>
                </div>
                <el-button
                  v-if="!isTerminal && clauseOptions.length > 0"
                  link
                  type="primary"
                  size="small"
                  @click="addCitationToSection(sec)"
                >
                  + 添加一条引文
                </el-button>
              </div>

              <el-alert
                v-if="
                  activeDetail.policy_status &&
                  activeDetail.policy_status !== 'active' &&
                  sectionNeedsStatusMarker(sec.section)
                "
                type="warning"
                :closable="false"
                show-icon
                class="status-marker-hint"
              >
                <template #title>
                  <span>
                    非现行政策须在本段正文中包含状态标记 [状态:{{ activeDetail.policy_status }}]
                  </span>
                  <el-button
                    v-if="!isTerminal"
                    link
                    type="primary"
                    size="small"
                    style="margin-left: 8px"
                    @click="insertStatusMarker(sec)"
                  >
                    一键补入标记
                  </el-button>
                </template>
              </el-alert>

              <div class="sec-field-label">段落解读正文</div>
              <el-input
                v-model="sec.content"
                type="textarea"
                :rows="3"
                :disabled="isTerminal"
                placeholder="请输入本段中文解读内容"
              />

              <div class="sec-field-label">
                引文与原文并排对照（{{ sec.citations.length }} 条）
              </div>
              <div v-if="!sec.citations.length" class="empty-cite-hint">
                本段暂无引文依据，请点击右上角「+ 添加一条引文」关联政策原文条款。
              </div>

              <div
                v-for="(cite, cIdx) in sec.citations"
                :key="`${sec.section}-cite-${cIdx}`"
                class="cite-pair-card"
                :class="{ 'is-error': Boolean(citationHardError(sec.section, cIdx)) }"
              >
                <div class="cite-pair-head">
                  <span class="cite-seq">引文 {{ cIdx + 1 }}</span>
                  <el-tag
                    v-if="citationHardError(sec.section, cIdx)"
                    type="danger"
                    size="small"
                    effect="plain"
                  >
                    {{ errorLabel(citationHardError(sec.section, cIdx)!) }}
                  </el-tag>
                  <div v-if="!isTerminal" class="cite-pair-actions">
                    <el-button
                      size="small"
                      type="primary"
                      plain
                      @click="alignCitationToClause(cite)"
                    >
                      一键对齐原文
                    </el-button>
                    <el-button
                      size="small"
                      link
                      type="danger"
                      @click="removeCitationFromSection(sec, cIdx)"
                    >
                      删除此引文
                    </el-button>
                  </div>
                </div>

                <div v-if="!isTerminal" class="clause-picker-row">
                  <span class="picker-label">关联政策条款：</span>
                  <el-select
                    :model-value="findClauseById(cite.clause_id) ? cite.clause_id : ''"
                    filterable
                    placeholder="搜索并选择对应的政策原文条款"
                    size="small"
                    style="flex: 1; min-width: 220px"
                    @change="(val: string) => selectClauseForCitation(sec, cIdx, val)"
                  >
                    <el-option
                      v-for="cl in clauseOptions"
                      :key="cl.clause_id"
                      :label="clauseOptionLabel(cl)"
                      :value="cl.clause_id"
                    />
                  </el-select>
                </div>

                <div class="cite-compare-grid">
                  <div class="compare-col">
                    <div class="compare-col-title">AI 摘录文字</div>
                    <el-input
                      v-model="cite.quote"
                      type="textarea"
                      :rows="3"
                      :disabled="isTerminal"
                      placeholder="请保持与右侧政策原文切片逐字一致，或点击上方「一键对齐原文」"
                    />
                  </div>
                  <div class="compare-col">
                    <div class="compare-col-title">
                      对应政策原文条款
                      <span v-if="findClauseById(cite.clause_id)" class="clause-badge">
                        {{ clauseDisplayLabel(findClauseById(cite.clause_id)!) }}
                        <template v-if="findClauseById(cite.clause_id)?.page_no">
                          · 第 {{ findClauseById(cite.clause_id)?.page_no }} 页
                        </template>
                      </span>
                    </div>
                    <div v-if="findClauseById(cite.clause_id)" class="source-clause-box">
                      {{ findClauseById(cite.clause_id)!.text }}
                    </div>
                    <div v-else class="source-clause-missing">
                      未找到对应条款，请从上方下拉框重新关联政策原文条款。
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div class="sub-block">
          <div class="sub-title">审核备注</div>
          <el-input
            v-model="decisionNote"
            :disabled="isTerminal"
            placeholder="选填审核意见，将追加写入历史时间线"
          />
        </div>

        <div v-if="activeDetail.history.length" class="sub-block">
          <div class="sub-title">审核历史（只追加）</div>
          <ul class="history-list">
            <li v-for="(h, idx) in activeDetail.history" :key="idx">
              <span class="h-time">{{ formatReadableTime(h.at) }}</span>
              <strong>{{ h.actor || '审核员' }}</strong>
              <span>执行「{{ actionLabel(h.action) }}」</span>
              <span class="h-trans">{{ statusLabel(h.from_status) }} → {{ statusLabel(h.to_status) }}</span>
              <span v-if="h.note" class="h-note">（{{ h.note }}）</span>
            </li>
          </ul>
        </div>
      </div>

      <template #footer>
        <div class="dialog-foot">
          <div class="foot-left">
            <el-button
              v-if="activeDetail && !isTerminal"
              plain
              :loading="regenerating"
              :disabled="submitting"
              @click="handleRegenerate"
            >
              AI 重新生成解读
            </el-button>
          </div>
          <div class="foot-right">
            <el-button @click="dialogVisible = false">关闭</el-button>
            <template v-if="activeDetail && !isTerminal">
              <el-button
                v-if="activeDetail.status === 'pending'"
                type="warning"
                :loading="submitting"
                :disabled="regenerating"
                @click="handleDecision('request_revision')"
              >
                退回修改
              </el-button>
              <el-button
                type="danger"
                plain
                :loading="submitting"
                :disabled="regenerating"
                @click="handleDecision('reject')"
              >
                驳回
              </el-button>
              <el-button
                type="primary"
                :loading="submitting"
                :disabled="regenerating"
                @click="handleDecision('revise')"
              >
                保存修改并重检
              </el-button>
              <el-button
                type="success"
                :disabled="hasActiveHardErrors || regenerating"
                :loading="submitting"
                @click="handleDecision('approve')"
              >
                通过
              </el-button>
            </template>
          </div>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.review-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.toolbar-card,
.table-card {
  border-radius: 12px;
  border: 1px solid var(--line);
}

.toolbar-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.title-group {
  display: flex;
  align-items: center;
  gap: 10px;
}

.page-title {
  margin: 0;
  font-size: 18px;
  font-weight: 700;
  color: var(--navy);
}

.filter-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.policy-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.policy-cell-title {
  font-weight: 600;
  color: var(--navy);
  line-height: 1.4;
}

.policy-cell-ref {
  font-size: 11.5px;
  color: var(--mut);
}

.time-cell {
  font-size: 12.5px;
  color: var(--txt-sec);
  white-space: nowrap;
}

.loading-box {
  padding: 28px;
  text-align: center;
  color: var(--mut);
}

.detail-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  max-height: 68vh;
  overflow-y: auto;
  padding-right: 4px;
}

.detail-summary-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.summary-policy-title {
  font-size: 15px;
  color: var(--navy);
}

.summary-tags {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.code-text {
  font-size: 12px;
  color: var(--mut);
}

.guard-alert {
  margin-top: 2px;
}

.sub-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.sub-title {
  font-size: 13px;
  font-weight: 700;
  color: var(--navy);
}

.error-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.error-item {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 6px 10px;
  border-radius: 8px;
  background: var(--bg);
  border: 1px solid var(--line);
  font-size: 12.5px;
}

.error-item.clickable {
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.error-item.clickable:hover {
  border-color: var(--blue);
  background: var(--blue-soft);
}

.err-desc {
  color: var(--txt);
}

.err-token-pill {
  padding: 1px 8px;
  border-radius: 999px;
  background: #fff7ed;
  border: 1px solid #fed7aa;
  color: #c2410c;
  font-size: 12px;
  font-weight: 600;
}

.err-meta,
.h-time,
.h-note,
.muted {
  color: var(--mut);
  font-size: 12px;
}

.facts-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.sections-stack {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.sec-card {
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: var(--card);
  display: flex;
  flex-direction: column;
  gap: 8px;
  transition: border-color 0.2s, box-shadow 0.2s;
}

.sec-card.has-hard {
  border-color: #fca5a5;
}

.sec-card.is-flash {
  border-color: var(--blue);
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.16);
}

.sec-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.sec-card-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.sec-index {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--blue-soft);
  color: var(--blue);
  font-size: 11.5px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.sec-name {
  font-size: 14px;
  font-weight: 700;
  color: var(--navy);
}

.status-marker-hint {
  margin: 2px 0;
}

.sec-field-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--txt-sec);
  margin-top: 2px;
}

.empty-cite-hint {
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px dashed #fca5a5;
  background: #fef2f2;
  color: #b91c1c;
  font-size: 12px;
}

.cite-pair-card {
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--bg);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cite-pair-card.is-error {
  border-color: #f87171;
  background: #fff5f5;
}

.cite-pair-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.cite-seq {
  font-size: 12px;
  font-weight: 700;
  color: var(--navy);
}

.cite-pair-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}

.clause-picker-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.picker-label {
  font-size: 12px;
  color: var(--txt-sec);
  white-space: nowrap;
}

.cite-compare-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.compare-col {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.compare-col-title {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--txt-sec);
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.clause-badge {
  font-weight: 500;
  color: var(--blue);
}

.source-clause-box {
  padding: 8px 10px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--card);
  color: var(--txt);
  font-size: 12.5px;
  line-height: 1.55;
  max-height: 132px;
  overflow-y: auto;
  white-space: pre-wrap;
  word-break: break-word;
}

.source-clause-missing {
  padding: 10px;
  border-radius: 6px;
  border: 1px dashed #fca5a5;
  background: #fef2f2;
  color: #b91c1c;
  font-size: 12px;
  line-height: 1.5;
}

.history-list {
  margin: 0;
  padding-left: 18px;
  font-size: 12.5px;
  line-height: 1.8;
}

.history-list li {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.h-trans {
  color: var(--blue);
  font-weight: 600;
}

.dialog-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.foot-left,
.foot-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

@media (max-width: 760px) {
  .cite-compare-grid {
    grid-template-columns: 1fr;
  }
}
</style>
