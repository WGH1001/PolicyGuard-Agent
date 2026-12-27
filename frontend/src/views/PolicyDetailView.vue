<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { policyApi, policyLibraryApi, watchlistApi } from '@/api'
import type {
  CitationItem,
  InterpretationResponse,
  PolicyClauseItem,
  PolicyDetailResponse,
  PolicyUpdateCheckResponse,
  WatchlistItem,
} from '@/api/types'
import CitationPanel from '@/components/CitationPanel.vue'
import ClauseDiffDrawer from '@/components/ClauseDiffDrawer.vue'
import CopyActionBtn from '@/components/CopyActionBtn.vue'
import SelfCheckPanel from '@/components/SelfCheckPanel.vue'
import { useAuthStore } from '@/stores/auth'
import { cleanPolicyTitle } from '@/utils/policyTitle'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const hasHistoryBack = computed(
  () => typeof window !== 'undefined' && window.history.length > 1 && Boolean(window.history.state?.back),
)

function goBack(): void {
  if (hasHistoryBack.value) {
    router.back()
  } else {
    void router.push('/policies')
  }
}

const loadingDetail = ref(false)
const loadingInterp = ref(false)
const generating = ref(false)
const detailError = ref<string | null>(null)
const interpNotice = ref<{ kind: 'no_active' | 'unconfirmed' | 'error'; text: string } | null>(null)
const policy = ref<PolicyDetailResponse | null>(null)
const interpretation = ref<InterpretationResponse | null>(null)
const activeTab = ref<'interpretation' | 'self-check' | 'clauses'>('interpretation')
const highlighted = ref<{ clauseKey: string; start: number; end: number; quote: string } | null>(null)
const watchlistEntry = ref<WatchlistItem | null>(null)
const claimingWatch = ref(false)
const diffDrawerOpen = ref(false)
const diffCompareTo = ref<string | null>(null)
const checkingUpdate = ref(false)
const updateCheckResult = ref<PolicyUpdateCheckResponse | null>(null)

const FIXED_SECTIONS = ['一句话结论', '谁可能受影响', '关键条件与时间', '下一步建议', '原文出处'] as const

const currentPolicyId = computed(() => String(route.params.id || '').trim())
const isLinkOnly = computed(() => policy.value?.content_status === 'link_only')

function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null
  const trimmed = url.trim()
  if (/^https?:\/\//i.test(trimmed)) return trimmed
  return null
}

function statusLabel(status: string): string {
  if (status === 'active') return '现行有效'
  if (status === 'closed') return '已关闭/失效'
  if (status === 'expired') return '已过期'
  if (status === 'superseded') return '已被替代'
  if (status === 'revoked' || status === 'repealed') return '已废止'
  return status || '未知状态'
}

function clauseDisplayLabel(cl: PolicyClauseItem): string {
  if (cl.clause_no && cl.clause_no.trim()) return cl.clause_no.trim()
  return `原文段 ${cl.seq}`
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
    return {
      status,
      code: obj.code,
      message: obj.message || '请求失败，请稍后重试',
    }
  }
  if (typeof detail === 'string') {
    return { status, message: detail }
  }
  return { status, message: anyErr?.message || '请求失败，请稍后重试' }
}

const orderedSections = computed(() => {
  const list = interpretation.value?.sections || []
  const byName = new Map(list.map((s) => [s.section, s]))
  return FIXED_SECTIONS.map((name) => ({
    section: name,
    content: byName.get(name)?.content || '',
    citations: (interpretation.value?.citations || []).filter((c) => c.section === name),
  }))
})

const softHintCount = computed(() => {
  const interp = interpretation.value
  if (!interp || interp.status !== 'published') return 0
  const softErrs = (interp.errors || []).filter((e) => e.code === 'fact_semantics_uncertain')
  if (softErrs.length > 0) return softErrs.length
  return (interp.facts || []).filter((f) => f.literal_found && !f.semantic_verified).length
})

function clauseParts(cl: PolicyClauseItem): Array<{ text: string; hit: boolean }> {
  const hl = highlighted.value
  if (!hl || hl.clauseKey !== cl.clause_id) {
    return [{ text: cl.text, hit: false }]
  }
  const relStart = hl.start - cl.char_start
  const relEnd = hl.end - cl.char_start
  if (relStart >= 0 && relEnd > relStart && relEnd <= cl.text.length) {
    return [
      { text: cl.text.slice(0, relStart), hit: false },
      { text: cl.text.slice(relStart, relEnd), hit: true },
      { text: cl.text.slice(relEnd), hit: false },
    ].filter((p) => p.text.length > 0)
  }
  const idx = cl.text.indexOf(hl.quote)
  if (idx >= 0) {
    return [
      { text: cl.text.slice(0, idx), hit: false },
      { text: cl.text.slice(idx, idx + hl.quote.length), hit: true },
      { text: cl.text.slice(idx + hl.quote.length), hit: false },
    ].filter((p) => p.text.length > 0)
  }
  return [{ text: cl.text, hit: false }]
}

async function locateCitation(item: CitationItem): Promise<void> {
  highlighted.value = {
    clauseKey: item.clause_id,
    start: item.char_start,
    end: item.char_end,
    quote: item.quote,
  }
  activeTab.value = 'clauses'
  await nextTick()
  const el = document.getElementById(`clause-seq-${item.clause_seq || ''}`)
  if (el) {
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }
}

async function locateSelfCheck(payload: {
  clause_seq: number | null
  char_start: number | null
  char_end: number | null
  quote: string
}): Promise<void> {
  const matched = policy.value?.clauses.find((c) =>
    payload.clause_seq !== null ? c.seq === payload.clause_seq : c.text.includes(payload.quote),
  )
  if (matched) {
    highlighted.value = {
      clauseKey: matched.clause_id,
      start: payload.char_start ?? matched.char_start,
      end: payload.char_end ?? matched.char_end,
      quote: payload.quote,
    }
  }
  activeTab.value = 'clauses'
  await nextTick()
  const targetSeq = matched?.seq ?? payload.clause_seq
  if (targetSeq) {
    const el = document.getElementById(`clause-seq-${targetSeq}`)
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }
  }
}

async function loadInterpretation(pid: string): Promise<void> {
  loadingInterp.value = true
  interpNotice.value = null
  try {
    interpretation.value = await policyApi.getInterpretation(pid)
  } catch (err) {
    const parsed = extractApiError(err)
    interpretation.value = null
    if (parsed.status === 404 && parsed.code === 'no_active_enterprise') {
      interpNotice.value = {
        kind: 'no_active',
        text: '尚未激活主体画像。请先前往主体画像页创建或激活主体档案后，再查看或生成专属五段式解读。',
      }
    } else if (parsed.status === 409 && parsed.code === 'profile_not_confirmed') {
      interpNotice.value = {
        kind: 'unconfirmed',
        text: '当前激活主体画像尚未人工确认。请先确认画像信息后，再查看或生成五段式解读。',
      }
    } else {
      interpNotice.value = {
        kind: 'error',
        text: parsed.message,
      }
    }
  } finally {
    loadingInterp.value = false
  }
}

async function loadAll(): Promise<void> {
  const pid = currentPolicyId.value
  if (!pid) return
  loadingDetail.value = true
  detailError.value = null
  policy.value = null
  interpretation.value = null
  highlighted.value = null
  interpNotice.value = null
  watchlistEntry.value = null
  updateCheckResult.value = null
  diffCompareTo.value = null
  try {
    policy.value = await policyApi.detail(pid)
    void loadWatchlistEntry(pid)
    if (policy.value.content_status !== 'link_only') {
      await loadInterpretation(pid)
    } else {
      activeTab.value = 'interpretation'
    }
  } catch (err) {
    const parsed = extractApiError(err)
    detailError.value = parsed.status === 404 ? '未找到对应的政策文件' : parsed.message
  } finally {
    loadingDetail.value = false
  }
}

async function loadWatchlistEntry(pid: string): Promise<void> {
  try {
    const res = await watchlistApi.list()
    watchlistEntry.value = (res.items || []).find((it) => it.policy_id === pid) || null
  } catch {
    watchlistEntry.value = null
  }
}

async function handleClaimPolicy(): Promise<void> {
  if (!policy.value || claimingWatch.value) return
  claimingWatch.value = true
  try {
    const created = await watchlistApi.claim({ policy_id: policy.value.policy_id })
    watchlistEntry.value = created
    if (created.is_expired) {
      ElMessage.warning('该政策非现行状态，已以「已失效」加入关注台账并标红警示')
    } else {
      ElMessage.success('已加入关注台账，并同步生成申报日历节点')
    }
  } catch (err) {
    const parsed = extractApiError(err)
    if (parsed.code === 'watchlist_already_exists') {
      await loadWatchlistEntry(policy.value.policy_id)
      ElMessage.info('该政策已在关注台账中')
    } else if (parsed.code === 'no_active_enterprise' || parsed.code === 'profile_not_confirmed') {
      ElMessage.warning('请先创建、激活并确认主体画像后再加入关注台账')
    } else {
      ElMessage.error(parsed.message)
    }
  } finally {
    claimingWatch.value = false
  }
}

async function handleGenerate(): Promise<void> {
  if (!policy.value || isLinkOnly.value || generating.value) return
  generating.value = true
  interpNotice.value = null
  try {
    const res = await policyApi.generateInterpretation(policy.value.policy_id)
    interpretation.value = res
    if (res.status === 'published') {
      ElMessage.success('已生成五段式解读并通过引用逐字校验')
    } else if (res.status === 'pending_review') {
      ElMessage.warning('解读草稿未通过全部自动校验，已进入人工复核队列')
    }
  } catch (err) {
    const parsed = extractApiError(err)
    if (parsed.code === 'llm_not_configured' || parsed.code === 'strict_inner_policy_blocked') {
      interpNotice.value = {
        kind: 'error',
        text: '当前内网生成服务尚未完成配置，暂无法自动生成解读。请完成配置后再试。',
      }
    } else if (parsed.code === 'no_active_enterprise') {
      interpNotice.value = {
        kind: 'no_active',
        text: '请先创建并激活主体画像，再触发解读生成。',
      }
    } else if (parsed.code === 'profile_not_confirmed') {
      interpNotice.value = {
        kind: 'unconfirmed',
        text: '请先确认当前主体画像，再触发解读生成。',
      }
    } else {
      interpNotice.value = { kind: 'error', text: parsed.message }
    }
  } finally {
    generating.value = false
  }
}

async function handleCheckOfficialUpdate(): Promise<void> {
  if (!policy.value || isLinkOnly.value || checkingUpdate.value) return
  checkingUpdate.value = true
  updateCheckResult.value = null
  try {
    const res = await policyLibraryApi.checkUpdate(policy.value.policy_id)
    updateCheckResult.value = res
    if (res.status === 'unchanged') {
      ElMessage.success('官网正文核验一致，暂无更新')
    } else if (res.status === 'updated') {
      const ds = res.diff_summary
      const diffTxt = ds ? `修改 ${ds.modified} 条 · 新增 ${ds.added} 条 · 删除 ${ds.removed} 条` : ''
      ElMessage.success(diffTxt ? `检测到官网更新（${diffTxt}），已创建新版并保留旧版原文` : res.message)
      if (policy.value && policy.value.status === 'active') {
        policy.value.status = 'superseded'
        policy.value.is_non_active = true
      }
    } else if (res.status === 'already_recorded') {
      ElMessage.info(res.message)
    } else {
      ElMessage.warning(res.message || '官网检测未完成，请稍后重试')
    }
  } catch (err) {
    ElMessage.error(extractApiError(err).message || '检测官网更新失败')
  } finally {
    checkingUpdate.value = false
  }
}

function openDefaultDiff(): void {
  diffCompareTo.value = null
  diffDrawerOpen.value = true
}

function openUpdatedDiff(targetPolicyId: string): void {
  diffCompareTo.value = targetPolicyId
  diffDrawerOpen.value = true
}

watch(currentPolicyId, () => {
  void loadAll()
}, { immediate: true })
</script>

<template>
  <div class="detail-page">
    <div class="top-nav-row">
      <el-button link type="primary" @click="goBack">
        {{ hasHistoryBack ? '← 返回上一页' : '← 返回政策库' }}
      </el-button>
    </div>

    <el-card v-if="loadingDetail" shadow="never" class="block-card">
      <div class="loading-box">正在加载政策详情与原文条款…</div>
    </el-card>

    <el-result
      v-else-if="detailError"
      icon="error"
      title="无法加载政策详情"
      :sub-title="detailError"
    >
      <template #extra>
        <el-button type="primary" @click="goBack">
          {{ hasHistoryBack ? '返回上一页' : '返回政策库' }}
        </el-button>
      </template>
    </el-result>

    <template v-else-if="policy">
      <el-card shadow="never" class="block-card meta-card">
        <div class="meta-head">
          <div class="title-block">
            <h1 class="policy-title">{{ cleanPolicyTitle(policy.title) }}</h1>
            <div class="tag-strip">
              <el-tag :type="policy.is_non_active ? 'danger' : 'success'" effect="dark" size="small">
                {{ statusLabel(policy.status) }}
              </el-tag>
              <el-tag v-if="isLinkOnly" type="warning" effect="plain" size="small">
                {{ policy.body_status_label || '正文待补充（仅外链）' }}
              </el-tag>
              <el-tag v-else type="success" effect="plain" size="small">
                含原文正文 · {{ policy.clauses.length }} 段
              </el-tag>
              <el-tag v-if="policy.region_name" size="small" effect="light">{{ policy.region_name }}</el-tag>
              <el-tag v-if="policy.policy_type" size="small" effect="light">{{ policy.policy_type }}</el-tag>
            </div>
          </div>

          <div class="head-actions">
            <template v-if="watchlistEntry">
              <el-tag
                :type="watchlistEntry.is_expired ? 'danger' : 'success'"
                size="small"
                effect="plain"
              >
                已在台账 · {{ watchlistEntry.status_label }}
              </el-tag>
              <el-button size="small" link type="primary" @click="router.push('/watchlist')">
                查看台账 →
              </el-button>
            </template>
            <el-button
              v-else
              size="small"
              type="primary"
              plain
              :loading="claimingWatch"
              @click="handleClaimPolicy"
            >
              加入关注台账
            </el-button>
            <el-button
              v-if="!isLinkOnly"
              size="small"
              type="primary"
              @click="router.push({ path: '/qa', query: { policy_id: policy.policy_id } })"
            >
              针对本政策提问
            </el-button>
            <el-button
              v-if="authStore.isAdmin && !isLinkOnly && safeExternalUrl(policy.source_url)"
              size="small"
              plain
              :loading="checkingUpdate"
              @click="handleCheckOfficialUpdate"
            >
              检测官网更新
            </el-button>
            <el-button size="small" plain @click="openDefaultDiff">
              版本对照
            </el-button>
            <a
              v-if="safeExternalUrl(policy.source_url)"
              :href="safeExternalUrl(policy.source_url)!"
              target="_blank"
              rel="noopener noreferrer"
              class="official-link-btn"
            >
              官方原文 ↗
            </a>
          </div>
        </div>

        <el-alert
          v-if="updateCheckResult && (updateCheckResult.new_policy_id || updateCheckResult.existing_policy_id)"
          type="success"
          show-icon
          :closable="true"
          class="non-active-alert"
          @close="updateCheckResult = null"
        >
          <template #title>
            <div class="update-banner-row">
              <span>
                {{ updateCheckResult.message }}
                <template v-if="updateCheckResult.diff_summary">
                  （修改 {{ updateCheckResult.diff_summary.modified }} · 新增 {{ updateCheckResult.diff_summary.added }} · 删除 {{ updateCheckResult.diff_summary.removed }}）
                </template>
              </span>
              <div class="update-banner-actions">
                <el-button
                  size="small"
                  type="primary"
                  plain
                  @click="openUpdatedDiff((updateCheckResult.new_policy_id || updateCheckResult.existing_policy_id)!)"
                >
                  查看新旧条款对比
                </el-button>
                <el-button
                  size="small"
                  type="primary"
                  @click="router.push(`/policies/${encodeURIComponent((updateCheckResult.new_policy_id || updateCheckResult.existing_policy_id)!)}`)"
                >
                  前往新版详情 →
                </el-button>
              </div>
            </div>
          </template>
        </el-alert>

        <el-alert
          v-if="policy.is_non_active"
          type="error"
          show-icon
          :closable="false"
          class="non-active-alert"
          :title="`当前政策处于非现行状态（[状态:${policy.status}] · ${statusLabel(policy.status)}），仅供参考，请核对官方最新替代文件。`"
        />

        <div class="meta-grid">
          <div v-if="policy.issuer" class="meta-item">
            <span class="meta-label">发文机关</span>
            <span class="meta-val">{{ policy.issuer }}</span>
          </div>
          <div v-if="policy.document_no" class="meta-item">
            <span class="meta-label">文号</span>
            <span class="meta-val meta-val-inline">
              <span>{{ policy.document_no }}</span>
              <CopyActionBtn :text="policy.document_no" label="复制文号" />
            </span>
          </div>
          <div v-if="policy.published_at" class="meta-item">
            <span class="meta-label">发布日期</span>
            <span class="meta-val">{{ policy.published_at }}</span>
          </div>
          <div v-if="policy.effective_from" class="meta-item">
            <span class="meta-label">生效日期</span>
            <span class="meta-val">{{ policy.effective_from }}</span>
          </div>
          <div v-if="policy.effective_to" class="meta-item">
            <span class="meta-label">失效日期</span>
            <span class="meta-val">{{ policy.effective_to }}</span>
          </div>
          <div v-if="policy.deadline" class="meta-item">
            <span class="meta-label">申报截止</span>
            <span class="meta-val">{{ policy.deadline }}</span>
          </div>
        </div>
      </el-card>

      <el-card v-if="isLinkOnly" shadow="never" class="block-card">
        <el-alert
          type="warning"
          show-icon
          :closable="false"
          title="正文待补充（仅外链）"
          description="本政策当前仅有官方元数据与外部链接，未收录完整正文，不进入自动解读与逐字引用校验链路。请直接前往官方原文链接查阅。"
        />
        <div v-if="safeExternalUrl(policy.source_url)" class="link-only-action">
          <a
            :href="safeExternalUrl(policy.source_url)!"
            target="_blank"
            rel="noopener noreferrer"
            class="official-link-btn"
          >
            打开官方原文链接 ↗
          </a>
        </div>
      </el-card>

      <el-card v-else shadow="never" class="block-card">
        <el-tabs v-model="activeTab">
          <el-tab-pane label="五段式预检解读" name="interpretation">
            <div v-if="loadingInterp" class="loading-box">正在读取已发布解读…</div>

            <div v-else-if="interpNotice" class="interp-notice-box">
              <el-alert
                :type="interpNotice.kind === 'error' ? 'warning' : 'info'"
                show-icon
                :closable="false"
                :title="interpNotice.text"
              />
              <div v-if="interpNotice.kind === 'no_active' || interpNotice.kind === 'unconfirmed'" class="notice-actions">
                <el-button type="primary" size="small" @click="router.push('/enterprises')">
                  前往主体画像 →
                </el-button>
              </div>
              <div v-else class="notice-actions">
                <el-button
                  v-if="policy.auto_interpretation_enabled"
                  size="small"
                  :loading="generating"
                  @click="handleGenerate"
                >
                  重试生成解读
                </el-button>
              </div>
            </div>

            <div v-else-if="generating" class="loading-box">
              正在生成（可能 30–60 秒），完成后将自动执行逐字引用与事实校验…
            </div>

            <div v-else-if="interpretation?.status === 'pending_review'" class="state-box">
              <el-alert
                type="warning"
                show-icon
                :closable="false"
                title="正在人工复核中"
                description="本政策最新解读草稿未通过全部自动引用或事实核查规则，已转交人工复核队列，复核通过前不展示未核验正文。"
              />
              <div v-if="authStore.isReviewer" class="review-jump-row">
                <el-button
                  type="primary"
                  size="small"
                  @click="
                    router.push({
                      path: '/admin/review',
                      query: {
                        review_id: interpretation.review_code || undefined,
                        policy_id: policy.policy_id,
                      },
                    })
                  "
                >
                  前往人工复核处理 →
                </el-button>
                <span v-if="interpretation.review_code" class="review-code-muted">
                  队列参考：{{ interpretation.review_code }}
                </span>
              </div>
            </div>

            <div v-else-if="interpretation?.status === 'published'" class="interp-content">
              <div class="interp-toolbar">
                <div class="toolbar-left">
                  <el-tag type="success" size="small" effect="plain">已通过引用逐字校验</el-tag>
                  <el-tag v-if="interpretation.stale" type="warning" size="small" effect="plain">
                    政策信息已更新，建议重新生成
                  </el-tag>
                </div>
                <div class="toolbar-actions">
                  <el-button
                    size="small"
                    link
                    type="primary"
                    @click="router.push({ path: '/handout', query: { policy_id: policy.policy_id } })"
                  >
                    一页纸速递 →
                  </el-button>
                  <el-button size="small" link type="primary" @click="activeTab = 'self-check'">
                    适用条件自评 →
                  </el-button>
                  <el-button
                    size="small"
                    :loading="generating"
                    @click="handleGenerate"
                  >
                    重新生成解读
                  </el-button>
                </div>
              </div>

              <el-alert
                v-if="softHintCount > 0"
                type="warning"
                show-icon
                :closable="false"
                class="soft-hint-alert"
                :title="`提示：本解读包含日期、金额或文号等总结表述（共 ${softHintCount} 处），机器已核验字面出处，请结合下方逐字原文核对语义。`"
              />

              <div class="section-list">
                <div
                  v-for="sec in orderedSections"
                  :key="sec.section"
                  class="section-card"
                >
                  <div class="section-head-row">
                    <h3 class="section-title">{{ sec.section }}</h3>
                    <CopyActionBtn v-if="sec.content" :text="sec.content" label="复制本段" />
                  </div>
                  <p class="section-body">{{ sec.content || '（暂无内容）' }}</p>
                  <CitationPanel
                    v-if="sec.citations.length"
                    :citations="sec.citations"
                    @locate="locateCitation"
                  />
                </div>
              </div>

              <div v-if="interpretation.facts.length" class="facts-block">
                <div class="facts-title">事实核查摘要（仅校验来源出处，语义仍需人工判断）</div>
                <div class="facts-tags">
                  <el-tag
                    v-for="(fact, idx) in interpretation.facts"
                    :key="`${fact.section}-${fact.token}-${idx}`"
                    :type="fact.literal_found ? 'info' : 'danger'"
                    size="small"
                    effect="plain"
                  >
                    {{ fact.token }} · {{ fact.literal_found ? '已命中原文或元数据' : '未命中来源' }}
                  </el-tag>
                </div>
              </div>
            </div>

            <div v-else class="state-box">
              <el-empty description="暂无已发布的五段式解读">
                <el-button
                  type="primary"
                  :loading="generating"
                  @click="handleGenerate"
                >
                  {{ generating ? '正在生成（可能 30–60 秒）' : '生成五段式解读' }}
                </el-button>
              </el-empty>
            </div>
          </el-tab-pane>

          <el-tab-pane label="适用条件自评" name="self-check">
            <SelfCheckPanel
              :policy-id="policy.policy_id"
              @locate="locateSelfCheck"
            />
          </el-tab-pane>

          <el-tab-pane :label="`原文条款（${policy.clauses.length}）`" name="clauses">
            <div v-if="!policy.clauses.length" class="empty-clauses">
              暂无已切分的条款记录
            </div>
            <div v-else class="clause-list">
              <div
                v-for="cl in policy.clauses"
                :id="`clause-seq-${cl.seq}`"
                :key="cl.clause_id"
                class="clause-item"
                :class="{ 'is-highlighted': highlighted?.clauseKey === cl.clause_id }"
              >
                <div class="clause-head">
                  <div class="clause-head-left">
                    <el-tag size="small" effect="plain">{{ clauseDisplayLabel(cl) }}</el-tag>
                    <span v-if="cl.page_no" class="clause-meta">第 {{ cl.page_no }} 页</span>
                  </div>
                  <CopyActionBtn :text="cl.text" label="复制条款" />
                </div>
                <div class="clause-text">
                  <template v-for="(part, idx) in clauseParts(cl)" :key="idx">
                    <mark v-if="part.hit" class="quote-highlight">{{ part.text }}</mark>
                    <span v-else>{{ part.text }}</span>
                  </template>
                </div>
              </div>
            </div>
          </el-tab-pane>
        </el-tabs>
      </el-card>

      <el-alert
        type="info"
        :closable="false"
        show-icon
        class="disclaimer-bar"
        :title="policy.disclaimer"
      />

      <ClauseDiffDrawer
        v-model="diffDrawerOpen"
        :policy-id="policy.policy_id"
        :compare-to="diffCompareTo"
        :policy-title="policy.title"
      />
    </template>
  </div>
</template>

<style scoped>
.detail-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.top-nav-row {
  display: flex;
  align-items: center;
}

.block-card {
  border-radius: 12px;
  border: 1px solid var(--line);
}

.meta-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.title-block {
  flex: 1;
  min-width: 240px;
}

.policy-title {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  color: var(--navy);
  line-height: 1.4;
}

.tag-strip {
  margin-top: 10px;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.head-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.official-link-btn {
  display: inline-block;
  padding: 6px 14px;
  border-radius: 8px;
  background: var(--blue-soft);
  color: var(--blue);
  font-size: 13px;
  font-weight: 600;
  text-decoration: none;
  border: 1px solid var(--line);
}

.official-link-btn:hover {
  border-color: var(--blue);
}

.non-active-alert {
  margin-top: 12px;
}

.update-banner-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.update-banner-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.meta-grid {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px dashed var(--line);
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 10px 16px;
}

.meta-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.meta-label {
  font-size: 11.5px;
  color: var(--mut);
}

.meta-val {
  font-size: 13px;
  color: var(--txt);
  font-weight: 500;
}

.meta-val-inline {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.link-only-action,
.notice-actions {
  margin-top: 12px;
}

.loading-box {
  padding: 28px 16px;
  text-align: center;
  color: var(--mut);
  font-size: 13.5px;
}

.state-box,
.interp-notice-box {
  padding: 12px 0;
}

.review-jump-row {
  margin-top: 12px;
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.review-code-muted {
  font-size: 11.5px;
  color: var(--mut);
  opacity: 0.78;
}

.interp-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.soft-hint-alert {
  margin-bottom: 12px;
}

.toolbar-left,
.toolbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.section-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.section-card {
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 14px 16px;
  background: var(--card);
}

.section-head-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
}

.section-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: var(--navy);
}

.section-body {
  margin: 0 0 10px;
  font-size: 14px;
  line-height: 1.75;
  color: var(--txt);
  white-space: pre-wrap;
}

.facts-block {
  margin-top: 14px;
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--line);
}

.facts-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--navy);
  margin-bottom: 8px;
}

.facts-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.clause-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.clause-item {
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 10px 14px;
  background: var(--card);
  transition: border-color 0.2s ease, background-color 0.2s ease;
}

.clause-item.is-highlighted {
  border-color: var(--amber);
  background: var(--amber-soft);
}

.clause-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}

.clause-head-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.clause-meta {
  font-size: 11.5px;
  color: var(--mut);
}

.clause-text {
  font-size: 13.5px;
  line-height: 1.7;
  color: var(--txt);
  white-space: pre-wrap;
  word-break: break-word;
}

.quote-highlight {
  background: var(--amber-soft);
  color: var(--txt);
  border-bottom: 1px solid var(--amber);
  padding: 1px 2px;
  border-radius: 3px;
}

.empty-clauses {
  padding: 24px;
  text-align: center;
  color: var(--mut);
  font-size: 13px;
}

.disclaimer-bar {
  border-radius: 10px;
}
</style>
