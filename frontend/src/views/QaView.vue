<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { qaApi } from '@/api'
import type { CitationItem, QaPolicyOption, QaRecordItem } from '@/api/types'
import { useProfileStore } from '@/stores/profile'
import CitationPanel from '@/components/CitationPanel.vue'

const router = useRouter()
const profileStore = useProfileStore()

const loadingPolicies = ref(false)
const loadingHistory = ref(false)
const asking = ref(false)
const policyOptions = ref<QaPolicyOption[]>([])
const selectedPolicyId = ref<string>('')
const questionText = ref('')
const latestResult = ref<QaRecordItem | null>(null)
const historyItems = ref<QaRecordItem[]>([])
const askError = ref<string | null>(null)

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

function extractApiError(err: unknown): { status?: number; code?: string; message: string } {
  const anyErr = err as {
    response?: { status?: number; data?: { detail?: unknown } }
    message?: string
  }
  const status = anyErr?.response?.status
  const detail = anyErr?.response?.data?.detail
  if (detail && typeof detail === 'object') {
    const obj = detail as { code?: string; message?: string }
    return { status, code: obj.code, message: obj.message || '提问失败，请稍后重试' }
  }
  return { status, message: anyErr?.message || '提问失败，请稍后重试' }
}

function handleLocate(item: CitationItem): void {
  if (item.policy_id) {
    void router.push(`/policies/${encodeURIComponent(item.policy_id)}`)
  }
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
    historyItems.value = res.items
  } catch {
    historyItems.value = []
  } finally {
    loadingHistory.value = false
  }
}

async function submitQuestion(preset?: string): Promise<void> {
  if (preset) {
    questionText.value = preset
  }
  const q = questionText.value.trim()
  if (!q) {
    ElMessage.warning('请输入问题后再提问')
    return
  }
  if (asking.value) return
  asking.value = true
  askError.value = null
  try {
    const res = await qaApi.ask({
      question: q,
      policy_id: selectedPolicyId.value || null,
    })
    latestResult.value = res
    await fetchHistory()
  } catch (err) {
    const parsed = extractApiError(err)
    if (parsed.code === 'llm_not_configured' || parsed.code === 'strict_inner_policy_blocked') {
      askError.value = '当前内网生成服务尚未完成配置，暂无法生成问答回复。'
    } else if (parsed.code === 'no_active_enterprise' || parsed.code === 'profile_not_confirmed') {
      askError.value = `${parsed.message}（也可在上方下拉框中直接选定单条政策进行客观事实提问）`
    } else {
      askError.value = parsed.message
    }
  } finally {
    asking.value = false
  }
}

function selectHistory(item: QaRecordItem): void {
  latestResult.value = item
  askError.value = null
}

onMounted(() => {
  void profileStore.fetchActive()
  void fetchPolicies()
  void fetchHistory()
})
</script>

<template>
  <div class="qa-page">
    <el-card shadow="never" class="block-card head-card">
      <div class="head-row">
        <div>
          <h2 class="page-title">可溯源政策问答</h2>
          <p class="page-sub">
            五类问题分流 · 资格裁决前置拦截 · 逐字引用校验 · 无原文依据必拒答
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
      </div>

      <div class="ask-controls">
        <el-select
          v-model="selectedPolicyId"
          :loading="loadingPolicies"
          clearable
          filterable
          placeholder="默认基于当前激活画像关联政策（或选定单条政策）"
          style="width: 100%; max-width: 460px"
        >
          <el-option
            v-for="opt in policyOptions"
            :key="opt.policy_id"
            :label="`${opt.title}${opt.status !== 'active' ? `（${opt.status}）` : ''}`"
            :value="opt.policy_id"
          />
        </el-select>

        <el-input
          v-model="questionText"
          type="textarea"
          :rows="3"
          placeholder="请输入围绕政策原文的问题，例如：研发费用加计扣除的比例标准是多少？"
          @keydown.ctrl.enter="submitQuestion()"
        />

        <div class="chips-and-btn">
          <div class="chip-group">
            <el-button
              v-for="pq in QUICK_QUESTIONS"
              :key="pq"
              size="small"
              plain
              @click="submitQuestion(pq)"
            >
              {{ pq }}
            </el-button>
          </div>
          <el-button type="primary" :loading="asking" @click="submitQuestion()">
            {{ asking ? '检索与生成中…' : '提问并核验引用' }}
          </el-button>
        </div>
      </div>
    </el-card>

    <el-alert
      v-if="askError"
      type="warning"
      show-icon
      :closable="false"
      :title="askError"
    />

    <el-card v-if="latestResult" shadow="never" class="block-card result-card">
      <div class="result-head">
        <div class="result-tags">
          <el-tag :type="latestResult.refused ? 'danger' : 'success'" effect="dark" size="small">
            {{ latestResult.refused ? '已拒答' : '已溯源回复' }}
          </el-tag>
          <el-tag type="info" effect="plain" size="small">
            分流：{{ qTypeLabel(latestResult.question_type) }}
          </el-tag>
          <el-tag v-if="latestResult.refused && latestResult.refusal_reason" type="warning" size="small" effect="plain">
            {{ refusalLabel(latestResult.refusal_reason) }}
          </el-tag>
          <span v-if="latestResult.policy_title" class="meta-policy">政策：{{ latestResult.policy_title }}</span>
        </div>
        <span v-if="latestResult.latency_ms !== null" class="meta-time">
          耗时 {{ latestResult.latency_ms }}ms
        </span>
      </div>

      <div class="result-question"><strong>问题：</strong>{{ latestResult.question }}</div>

      <div class="result-answer" :class="{ 'is-refused': latestResult.refused }">
        {{ latestResult.answer }}
      </div>

      <el-alert
        v-if="!latestResult.refused && latestResult.has_uncertain_semantics"
        type="warning"
        show-icon
        :closable="false"
        class="sem-alert"
        title="提示：本回答中的数字、日期或文号均已在原文片段中字面命中，但仅依据原文片段，语义仍需人工核对。"
      />

      <div v-if="latestResult.refused && latestResult.refusal_reason === 'qualification_judgment_forbidden' && latestResult.policy_id" class="guide-action">
        <el-button
          type="primary"
          size="small"
          @click="router.push(`/policies/${encodeURIComponent(latestResult.policy_id)}`)"
        >
          前往该政策适用条件自评清单 →
        </el-button>
      </div>

      <div v-if="latestResult.citations.length" class="result-citations">
        <CitationPanel
          title="逐字原文引用（点击跳转对应政策详情）"
          :citations="latestResult.citations"
          @locate="handleLocate"
        />
      </div>

      <el-alert
        type="info"
        show-icon
        :closable="false"
        class="qa-disclaimer"
        :title="latestResult.disclaimer"
      />
    </el-card>

    <el-card shadow="never" class="block-card">
      <div class="hist-head">
        <span class="hist-title">问答历史留痕（只追加，不覆盖）</span>
        <el-button link type="primary" size="small" :loading="loadingHistory" @click="fetchHistory">刷新</el-button>
      </div>
      <el-empty v-if="!historyItems.length" description="暂无问答记录" />
      <div v-else class="hist-list">
        <div
          v-for="item in historyItems"
          :key="item.id"
          class="hist-item"
          @click="selectHistory(item)"
        >
          <div class="hist-item-top">
            <el-tag :type="item.refused ? 'danger' : 'success'" size="small" effect="plain">
              {{ item.refused ? '已拒答' : '已答' }}
            </el-tag>
            <el-tag type="info" size="small" effect="plain">{{ qTypeLabel(item.question_type) }}</el-tag>
            <span class="hist-q">{{ item.question }}</span>
          </div>
          <span v-if="item.created_at" class="hist-time">{{ item.created_at }}</span>
        </div>
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.qa-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.block-card {
  border-radius: 12px;
  border: 1px solid var(--line);
}

.head-row {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.page-title {
  margin: 0;
  font-size: 18px;
  font-weight: 700;
  color: var(--navy);
}

.page-sub {
  margin: 4px 0 0;
  font-size: 12.5px;
  color: var(--mut);
}

.profile-chip {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 12px;
  border-radius: 8px;
  background: #f8fafc;
  border: 1px solid var(--line);
  font-size: 12.5px;
}

.chip-label {
  color: var(--mut);
}

.ask-controls {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.chips-and-btn {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.chip-group {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.result-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}

.result-tags {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.meta-policy,
.meta-time {
  font-size: 12px;
  color: var(--mut);
}

.result-question {
  font-size: 13.5px;
  color: var(--navy);
  margin-bottom: 8px;
}

.result-answer {
  padding: 12px 14px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid var(--line);
  font-size: 14px;
  line-height: 1.75;
  color: var(--txt);
  white-space: pre-wrap;
}

.result-answer.is-refused {
  background: #fff5f5;
  border-color: #fecaca;
}

.sem-alert,
.guide-action,
.result-citations,
.qa-disclaimer {
  margin-top: 10px;
}

.hist-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}

.hist-title {
  font-size: 14px;
  font-weight: 700;
  color: var(--navy);
}

.hist-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.hist-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid var(--line);
  cursor: pointer;
  flex-wrap: wrap;
}

.hist-item:hover {
  border-color: var(--blue);
  background: #f0f7ff;
}

.hist-item-top {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.hist-q {
  font-size: 13px;
  color: var(--txt);
}

.hist-time {
  font-size: 11.5px;
  color: var(--mut);
}
</style>
