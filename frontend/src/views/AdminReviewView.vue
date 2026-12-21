<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { reviewApi } from '@/api'
import type {
  InterpretationErrorItem,
  ReviewTaskDetail,
  ReviewTaskSummary,
} from '@/api/types'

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
const activeDetail = ref<ReviewTaskDetail | null>(null)
const decisionNote = ref('')
const reviseJsonText = ref('')
const reviseErrors = ref<InterpretationErrorItem[]>([])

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
  quote_mismatch: '引用文字与原文切片不逐字一致',
  status_marker_missing: '非现行政策缺少状态警示标记',
  fact_not_found: '数字、日期或文号未在引文或元数据中找到',
  fact_semantics_uncertain: '事实出现在非逐字解释句中，需人工复核语义',
}

function statusTagType(status: string): 'warning' | 'success' | 'danger' | 'info' {
  if (status === 'pending') return 'warning'
  if (status === 'needs_revision') return 'info'
  if (status === 'approved') return 'success'
  if (status === 'rejected') return 'danger'
  return 'info'
}

function statusLabel(status: string): string {
  if (status === 'pending') return '待审核'
  if (status === 'needs_revision') return '需修改'
  if (status === 'approved') return '已通过'
  if (status === 'rejected') return '已驳回'
  return status
}

function actionLabel(action?: string): string {
  if (action === 'approve') return '通过发布'
  if (action === 'reject') return '驳回'
  if (action === 'request_revision') return '退回修改'
  if (action === 'revise') return '改写重检'
  return action || '操作'
}

function errorLabel(err: InterpretationErrorItem): string {
  return err.message || ERROR_LABELS[err.code] || err.code
}

const filteredItems = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return list.value
  return list.value.filter(
    (it) =>
      (it.policy_title || '').toLowerCase().includes(kw) ||
      (it.review_code || '').toLowerCase().includes(kw),
  )
})

const isTerminal = computed(() => {
  const st = activeDetail.value?.status
  return st === 'approved' || st === 'rejected'
})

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
  try {
    const detail = await reviewApi.detail(row.review_code || row.id)
    activeDetail.value = detail
    reviseJsonText.value = JSON.stringify(detail.summary || {}, null, 2)
  } catch (err: unknown) {
    const msg = (err as { message?: string })?.message || '加载复核详情失败'
    ElMessage.error(msg)
    dialogVisible.value = false
  } finally {
    loadingDetail.value = false
  }
}

async function handleDecision(action: 'approve' | 'reject' | 'request_revision' | 'revise'): Promise<void> {
  if (!activeDetail.value || submitting.value) return
  let revisedPayload: Record<string, unknown> | undefined
  if (action === 'revise') {
    try {
      const parsed = JSON.parse(reviseJsonText.value)
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        ElMessage.error('改写内容必须是合法 JSON 对象')
        return
      }
      revisedPayload = parsed as Record<string, unknown>
    } catch {
      ElMessage.error('改写 JSON 格式有误，请修正后重试')
      return
    }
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
    reviseJsonText.value = JSON.stringify(res.review.summary || {}, null, 2)
    ElMessage.success(action === 'revise' ? '改写通过引用闸门并已发布' : '复核操作已记录')
    await fetchList()
  } catch (err: unknown) {
    const anyErr = err as {
      response?: { status?: number; data?: { detail?: { code?: string; message?: string; errors?: InterpretationErrorItem[] } } }
      message?: string
    }
    const detail = anyErr?.response?.data?.detail
    if (detail?.code === 'citation_gate_failed' && Array.isArray(detail.errors)) {
      reviseErrors.value = detail.errors
      ElMessage.warning('改写仍未通过引用闸门校验，请查看下方错误清单')
      await fetchList()
      if (activeDetail.value) {
        activeDetail.value = await reviewApi.detail(activeDetail.value.review_code || activeDetail.value.id)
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
    keyword.value = qReviewId || matched.policy_title || ''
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
          <el-input v-model="keyword" placeholder="搜索政策标题或审核编号" clearable style="width: 240px" />
          <el-button @click="fetchList">刷新</el-button>
        </div>
      </div>
    </el-card>

    <el-card shadow="never" class="table-card">
      <el-table v-loading="loading" :data="filteredItems" stripe style="width: 100%">
        <el-table-column prop="review_code" label="审核编号" width="210" show-overflow-tooltip />
        <el-table-column prop="policy_title" label="关联政策" min-width="240" show-overflow-tooltip />
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)" size="small">{{ statusLabel(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="校验风险" width="150">
          <template #default="{ row }">
            <el-tag v-if="row.has_hard_errors" type="danger" size="small" effect="plain">
              硬错误（{{ row.error_count }}）
            </el-tag>
            <el-tag v-else-if="row.error_count > 0" type="warning" size="small" effect="plain">
              待核语义（{{ row.error_count }}）
            </el-tag>
            <el-tag v-else type="success" size="small" effect="plain">无硬错误</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="入队时间" width="180" show-overflow-tooltip />
        <el-table-column label="操作" width="110" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openDetail(row)">查看复核</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="dialogVisible" title="复核详情与改写重检" width="820px" destroy-on-close>
      <div v-if="loadingDetail" class="loading-box">正在加载复核详情…</div>
      <div v-else-if="activeDetail" class="detail-body">
        <div class="detail-summary-row">
          <div><strong>关联政策：</strong>{{ activeDetail.policy_title || '未命名政策' }}</div>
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
            <span class="code-text">审核编号：{{ activeDetail.review_code }}</span>
          </div>
        </div>

        <el-alert
          v-if="activeDetail.has_hard_errors && !isTerminal"
          type="error"
          show-icon
          :closable="false"
          class="guard-alert"
          title="当前仍存在引用硬错误，禁止直接「通过」。请先修订草稿并点击「改写并重检」通过全部硬规则。"
        />

        <div class="sub-block">
          <div class="sub-title">当前错误清单（{{ (reviseErrors.length ? reviseErrors : activeDetail.errors).length }}）</div>
          <div v-if="!(reviseErrors.length ? reviseErrors : activeDetail.errors).length" class="muted">暂无未解决错误</div>
          <ul v-else class="error-list">
            <li v-for="(err, idx) in (reviseErrors.length ? reviseErrors : activeDetail.errors)" :key="idx">
              <el-tag type="danger" size="small" effect="plain">{{ err.code }}</el-tag>
              <span>{{ errorLabel(err) }}</span>
              <span v-if="err.section !== null && err.section !== undefined" class="err-meta">
                （段落：{{ err.section }}）
              </span>
            </li>
          </ul>
        </div>

        <div v-if="activeDetail.facts.length" class="sub-block">
          <div class="sub-title">事实核查清单（机器仅验证字面出处）</div>
          <div class="facts-tags">
            <el-tag
              v-for="(f, idx) in activeDetail.facts"
              :key="idx"
              :type="f.literal_found ? 'info' : 'danger'"
              size="small"
              effect="plain"
            >
              {{ f.token }} · {{ f.literal_found ? '已命中出处' : '未命中' }} · 待人工核验
            </el-tag>
          </div>
        </div>

        <div class="sub-block">
          <div class="sub-title">五段解读草稿（JSON 编辑后可点击「改写并重检」）</div>
          <el-input
            v-model="reviseJsonText"
            type="textarea"
            :rows="10"
            :disabled="isTerminal"
            placeholder="请输入包含 sections 的合法五段 JSON"
          />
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
              <span class="h-time">{{ h.at || '' }}</span>
              <strong>{{ h.actor || '审核员' }}</strong>
              <span>执行「{{ actionLabel(h.action) }}」</span>
              <span class="h-trans">{{ h.from_status }} → {{ h.to_status }}</span>
              <span v-if="h.note" class="h-note">（{{ h.note }}）</span>
            </li>
          </ul>
        </div>
      </div>

      <template #footer>
        <div class="dialog-foot">
          <el-button @click="dialogVisible = false">关闭</el-button>
          <template v-if="activeDetail && !isTerminal">
            <el-button
              v-if="activeDetail.status === 'pending'"
              type="warning"
              :loading="submitting"
              @click="handleDecision('request_revision')"
            >
              退回修改
            </el-button>
            <el-button
              type="danger"
              plain
              :loading="submitting"
              @click="handleDecision('reject')"
            >
              驳回
            </el-button>
            <el-button
              type="primary"
              :loading="submitting"
              @click="handleDecision('revise')"
            >
              改写并重检
            </el-button>
            <el-button
              type="success"
              :disabled="activeDetail.has_hard_errors"
              :loading="submitting"
              @click="handleDecision('approve')"
            >
              通过
            </el-button>
          </template>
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

.loading-box {
  padding: 24px;
  text-align: center;
  color: var(--mut);
}

.detail-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.detail-summary-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.summary-tags {
  display: flex;
  align-items: center;
  gap: 8px;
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
  gap: 6px;
}

.sub-title {
  font-size: 13px;
  font-weight: 700;
  color: var(--navy);
}

.error-list,
.history-list {
  margin: 0;
  padding-left: 18px;
  font-size: 12.5px;
  line-height: 1.75;
}

.error-list li {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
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

.h-trans {
  margin-left: 4px;
  color: var(--blue);
}

.dialog-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  flex-wrap: wrap;
}
</style>
