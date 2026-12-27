<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { matchApi } from '@/api'
import type { MatchExportFormat, MatchItem, MatchRelevance, MatchResponse } from '@/api/types'
import { useProfileStore } from '@/stores/profile'
import MatchTier from '@/components/MatchTier.vue'

const route = useRoute()
const router = useRouter()
const profileStore = useProfileStore()

function todayIso(): string {
  const now = new Date()
  const y = now.getFullYear()
  const m = String(now.getMonth() + 1).padStart(2, '0')
  const d = String(now.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

const loading = ref(false)
const refreshing = ref(false)
const exporting = ref(false)
const errorCode = ref('')
const errorMessage = ref('')

const asOf = ref(todayIso())
const includeClosed = ref(false)
const selectedTier = ref<'' | 'strong' | 'possible' | 'low'>('')
const keyword = ref('')

const matchData = ref<MatchResponse | null>(null)
let syncingRoute = false

const isResearchTeam = computed(() => matchData.value?.profile.subject_type === 'research_team')
const researchMeta = computed(() => matchData.value?.profile.research_meta || null)

function parseQueryString(val: unknown): string {
  if (typeof val === 'string') return val.trim()
  if (Array.isArray(val) && typeof val[0] === 'string') return val[0].trim()
  return ''
}

function readFiltersFromRoute(): void {
  const qAsOf = parseQueryString(route.query.as_of)
  asOf.value = /^\d{4}-\d{2}-\d{2}$/.test(qAsOf) ? qAsOf : todayIso()

  const qClosed = parseQueryString(route.query.include_closed).toLowerCase()
  includeClosed.value = qClosed === '1' || qClosed === 'true'

  const qTier = parseQueryString(route.query.tier)
  selectedTier.value =
    qTier === 'strong' || qTier === 'possible' || qTier === 'low' ? qTier : ''

  keyword.value = parseQueryString(route.query.keyword)
}

function buildFilterQuery(): Record<string, string> {
  const next: Record<string, string> = {}
  const defaultDate = todayIso()
  if (asOf.value && asOf.value !== defaultDate) next.as_of = asOf.value
  if (includeClosed.value) next.include_closed = '1'
  if (selectedTier.value) next.tier = selectedTier.value
  if (keyword.value.trim()) next.keyword = keyword.value.trim()
  return next
}

function syncFiltersToRoute(): void {
  const next = buildFilterQuery()
  const curAsOf = parseQueryString(route.query.as_of)
  const curClosed = parseQueryString(route.query.include_closed)
  const curTier = parseQueryString(route.query.tier)
  const curKeyword = parseQueryString(route.query.keyword)
  const same =
    (next.as_of || '') === curAsOf &&
    (next.include_closed || '') === curClosed &&
    (next.tier || '') === curTier &&
    (next.keyword || '') === curKeyword
  if (same) return
  syncingRoute = true
  void router.replace({ query: next }).finally(() => {
    syncingRoute = false
  })
}

const exportDialogVisible = ref(false)
const exportApplicableOnly = ref(true)
const exportTierStrong = ref(true)
const exportTierPossible = ref(true)
const exportTierLow = ref(false)

const exportSelectedTiers = computed<MatchRelevance[]>(() => {
  const list: MatchRelevance[] = []
  if (exportTierStrong.value) list.push('strong')
  if (exportTierPossible.value) list.push('possible')
  if (exportTierLow.value) list.push('low')
  return list
})

const estimatedExportCount = computed<number>(() => {
  const items = matchData.value?.items || []
  const tiers = new Set(exportSelectedTiers.value)
  return items.filter((it) => {
    if (!tiers.has(it.relevance)) return false
    if (exportApplicableOnly.value && (it.window_closed || it.status !== 'active')) {
      return false
    }
    return true
  }).length
})

const exportDisabled = computed<boolean>(
  () => errorCode.value === 'no_active_enterprise' || errorCode.value === 'profile_not_confirmed',
)

const strongItems = computed<MatchItem[]>(() =>
  (matchData.value?.items || []).filter((it) => it.relevance === 'strong'),
)
const possibleItems = computed<MatchItem[]>(() =>
  (matchData.value?.items || []).filter((it) => it.relevance === 'possible'),
)
const lowItems = computed<MatchItem[]>(() =>
  (matchData.value?.items || []).filter((it) => it.relevance === 'low'),
)

function extractApiError(err: unknown, fallback: string): { code: string; message: string } {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (detail && typeof detail === 'object') {
    return {
      code: String((detail as { code?: string }).code || ''),
      message: String((detail as { message?: string }).message || fallback),
    }
  }
  if (typeof detail === 'string' && detail.trim()) {
    return { code: '', message: detail }
  }
  if (err instanceof Error && err.message) {
    return { code: '', message: err.message }
  }
  return { code: '', message: fallback }
}

async function fetchMatches(): Promise<void> {
  syncFiltersToRoute()
  loading.value = true
  errorCode.value = ''
  errorMessage.value = ''
  try {
    const res = await matchApi.query({
      as_of: asOf.value || undefined,
      include_closed: includeClosed.value,
      tier: selectedTier.value || undefined,
      keyword: keyword.value.trim() || undefined,
    })
    matchData.value = res
    if (!profileStore.loaded) {
      void profileStore.fetchActive()
    }
  } catch (err) {
    matchData.value = null
    const parsed = extractApiError(err, '读取政策匹配结果失败')
    errorCode.value = parsed.code
    errorMessage.value = parsed.message
  } finally {
    loading.value = false
  }
}

async function handleRefreshSnapshot(): Promise<void> {
  refreshing.value = true
  try {
    await matchApi.refresh({
      as_of: asOf.value || undefined,
      include_closed: includeClosed.value,
    })
    ElMessage.success('已按当前激活画像重新计算并保存匹配快照')
    await fetchMatches()
  } catch (err) {
    const parsed = extractApiError(err, '重新计算匹配失败')
    ElMessage.error(parsed.message)
  } finally {
    refreshing.value = false
  }
}

function selectTierPill(tier: '' | 'strong' | 'possible' | 'low'): void {
  selectedTier.value = selectedTier.value === tier ? '' : tier
  void fetchMatches()
}

function resetFilters(): void {
  asOf.value = todayIso()
  includeClosed.value = false
  selectedTier.value = ''
  keyword.value = ''
  void fetchMatches()
}

async function runBatchExport(
  format: MatchExportFormat,
  applicableOnly: boolean,
  tiers: MatchRelevance[],
): Promise<void> {
  if (tiers.length === 0) {
    ElMessage.warning('请至少勾选一个匹配档位')
    return
  }
  exporting.value = true
  try {
    const res = await matchApi.exportBatch({
      format,
      as_of: asOf.value || undefined,
      applicable_only: applicableOnly,
      tiers,
      keyword: keyword.value.trim() || undefined,
    })
    exportDialogVisible.value = false
    if (res.count > 0) {
      ElMessage.success(`已导出 ${res.count} 篇政策（${res.filename}）`)
    } else {
      ElMessage.success(`已导出报告（${res.filename}）`)
    }
  } catch (err) {
    ElMessage.error(err instanceof Error && err.message ? err.message : '批量导出有效政策失败')
  } finally {
    exporting.value = false
  }
}

function handleExportCommand(command: string): void {
  if (command === 'docx') {
    void runBatchExport('docx', true, ['strong', 'possible'])
    return
  }
  if (command === 'csv') {
    void runBatchExport('csv', true, ['strong', 'possible'])
    return
  }
  if (command === 'batch-handout') {
    const query: Record<string, string> = {
      batch: '1',
      applicable_only: includeClosed.value ? '0' : '1',
      tiers: selectedTier.value || 'strong,possible',
    }
    if (asOf.value) query.as_of = asOf.value
    if (keyword.value.trim()) query.keyword = keyword.value.trim()
    void router.push({ path: '/handout', query })
    return
  }
  if (command === 'custom') {
    exportApplicableOnly.value = true
    exportTierStrong.value = true
    exportTierPossible.value = true
    exportTierLow.value = false
    exportDialogVisible.value = true
  }
}

watch(
  () => [route.query.as_of, route.query.include_closed, route.query.tier, route.query.keyword],
  () => {
    if (syncingRoute) return
    readFiltersFromRoute()
    void fetchMatches()
  },
)

onMounted(() => {
  readFiltersFromRoute()
  void fetchMatches()
})
</script>

<template>
  <div class="matches-page">
    <div class="page-head">
      <div>
        <h2>政策匹配雷达</h2>
        <p>确定性三级硬过滤（地区前缀 → 行业交集 → 窗口判定）与三档相关性打分，全程零模型猜测、无原因不展示。</p>
      </div>
      <div class="head-actions">
        <el-button @click="router.push('/enterprises')">切换 / 编辑画像</el-button>
        <el-dropdown
          trigger="click"
          :disabled="exportDisabled || exporting"
          @command="handleExportCommand"
        >
          <el-button :loading="exporting" :disabled="exportDisabled">
            批量导出有效政策 ▾
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="docx">导出 Word 汇总报告（.docx）</el-dropdown-item>
              <el-dropdown-item command="csv">导出 Excel 表格（.csv）</el-dropdown-item>
              <el-dropdown-item command="batch-handout" divided>
                批量生成一页纸（合并打印 / 存 PDF）
              </el-dropdown-item>
              <el-dropdown-item command="custom" divided>自定义导出范围…</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button
          type="primary"
          :loading="refreshing"
          :disabled="exportDisabled"
          @click="handleRefreshSnapshot"
        >
          重算并保存快照
        </el-button>
      </div>
    </div>

    <!-- 无激活主体引导 -->
    <el-card v-if="!loading && errorCode === 'no_active_enterprise'" shadow="never" class="state-card">
      <el-empty description="当前租户尚未激活任何主体画像，请先建立并激活主体档案。">
        <el-button type="primary" @click="router.push({ path: '/enterprises', query: { action: 'smart-intake' } })">
          立即智能建档
        </el-button>
        <el-button @click="router.push('/enterprises')">前往主体画像</el-button>
      </el-empty>
    </el-card>

    <!-- 画像未确认引导 -->
    <el-card v-else-if="!loading && errorCode === 'profile_not_confirmed'" shadow="never" class="state-card">
      <el-empty description="当前激活主体画像尚未完成人工确认，请确认所在地区与所属行业后再进行政策匹配。">
        <el-button type="primary" @click="router.push('/enterprises')">前往确认画像</el-button>
      </el-empty>
    </el-card>

    <!-- 其他错误 -->
    <el-alert
      v-else-if="errorMessage"
      type="error"
      show-icon
      :closable="false"
      :title="errorMessage"
    >
      <template #default>
        <el-button size="small" type="primary" link @click="fetchMatches">重试</el-button>
      </template>
    </el-alert>

    <template v-else>
      <!-- 激活画像摘要条 -->
      <el-card v-if="matchData" shadow="never" class="profile-bar">
        <div class="profile-summary-row">
          <div class="summary-left">
            <span class="ent-title">{{ matchData.profile.name }}</span>
            <el-tag
              size="small"
              :type="isResearchTeam ? 'success' : 'info'"
              effect="light"
            >
              {{ isResearchTeam ? '科研团队' : '企业' }}
            </el-tag>
            <el-tag size="small" type="primary" effect="light">{{ matchData.profile.region_name || '未填地区' }}</el-tag>
            <el-tag size="small" effect="plain">{{ matchData.profile.industry_name || '未填行业' }}</el-tag>
            <el-tag
              v-if="matchData.profile.scale && !isResearchTeam"
              size="small"
              type="info"
              effect="plain"
            >
              {{ matchData.profile.scale }}
            </el-tag>
          </div>
          <div class="summary-right">
            <span>已扫描 {{ matchData.total_policies_scanned }} 条政策</span>
            <span class="dot">·</span>
            <span>基准日 {{ matchData.as_of }}</span>
            <span class="dot">·</span>
            <span>耗时 {{ matchData.elapsed_ms }} ms</span>
          </div>
        </div>
        <div
          v-if="
            isResearchTeam &&
            researchMeta &&
            (researchMeta.institution ||
              researchMeta.research_fields?.length ||
              researchMeta.collab_enterprises?.length)
          "
          class="summary-tags research-meta-row"
        >
          <template v-if="researchMeta.institution">
            <span class="mini-label">依托机构：</span>
            <el-tag size="small" type="info" effect="plain">{{ researchMeta.institution }}</el-tag>
          </template>
          <template v-if="researchMeta.research_fields?.length">
            <span class="mini-label" :class="{ gap: Boolean(researchMeta.institution) }">核心研究方向：</span>
            <el-tag
              v-for="field in researchMeta.research_fields"
              :key="field"
              size="small"
              type="primary"
              effect="plain"
            >
              {{ field }}
            </el-tag>
          </template>
          <template v-if="researchMeta.collab_enterprises?.length">
            <span class="mini-label gap">产学研协同企业：</span>
            <el-tag
              v-for="corp in researchMeta.collab_enterprises"
              :key="corp"
              size="small"
              type="success"
              effect="plain"
            >
              {{ corp }}
            </el-tag>
          </template>
        </div>
        <div v-if="matchData.profile.keywords.length || matchData.profile.policy_types.length" class="summary-tags">
          <span v-if="matchData.profile.policy_types.length" class="mini-label">关注类型：</span>
          <el-tag v-for="pt in matchData.profile.policy_types" :key="pt" size="small" type="success" effect="plain">
            {{ pt }}
          </el-tag>
          <span v-if="!matchData.profile.policy_types.length" class="mini-hint">
            尚未设置关注政策类型（可在主体画像页补充，命中偏好可额外加分）
          </span>
          <span v-if="matchData.profile.keywords.length" class="mini-label gap">关键词：</span>
          <el-tag v-for="kw in matchData.profile.keywords" :key="kw" size="small" effect="plain">
            {{ kw }}
          </el-tag>
        </div>
      </el-card>

      <!-- 三档统计胶囊 -->
      <div v-if="matchData" class="tier-pills">
        <button
          type="button"
          class="pill-card strong"
          :class="{ active: selectedTier === 'strong' }"
          @click="selectTierPill('strong')"
        >
          <span class="pill-label">强相关（≥ 0.70）</span>
          <span class="pill-num">{{ matchData.counts.strong }}</span>
        </button>
        <button
          type="button"
          class="pill-card possible"
          :class="{ active: selectedTier === 'possible' }"
          @click="selectTierPill('possible')"
        >
          <span class="pill-label">可能相关（0.40–0.69）</span>
          <span class="pill-num">{{ matchData.counts.possible }}</span>
        </button>
        <button
          type="button"
          class="pill-card low"
          :class="{ active: selectedTier === 'low' }"
          @click="selectTierPill('low')"
        >
          <span class="pill-label">较低相关（&lt; 0.40 / 关闭）</span>
          <span class="pill-num">{{ matchData.counts.low }}</span>
        </button>
        <button
          type="button"
          class="pill-card total"
          :class="{ active: selectedTier === '' }"
          @click="selectTierPill('')"
        >
          <span class="pill-label">当前命中总计</span>
          <span class="pill-num">{{ matchData.counts.total }}</span>
        </button>
      </div>

      <!-- 筛选栏 -->
      <el-card shadow="never" class="filter-card">
        <div class="filter-row">
          <div class="filter-group">
            <label class="f-label">基准日</label>
            <el-input
              v-model="asOf"
              type="date"
              size="small"
              style="width: 155px"
              @change="fetchMatches"
            />
          </div>
          <div class="filter-group">
            <label class="f-label">关键词</label>
            <el-input
              v-model="keyword"
              size="small"
              clearable
              placeholder="搜政策标题 / 机关 / 文号"
              style="width: 220px"
              @keyup.enter="fetchMatches"
              @clear="fetchMatches"
            />
          </div>
          <div class="filter-group">
            <el-switch
              v-model="includeClosed"
              active-text="含已截止 / 未生效政策"
              inactive-text="仅有效窗口"
              @change="fetchMatches"
            />
          </div>
          <div class="filter-spacer"></div>
          <el-button size="small" type="primary" :loading="loading" @click="fetchMatches">查询</el-button>
          <el-button size="small" @click="resetFilters">重置</el-button>
        </div>
      </el-card>

      <el-alert
        v-if="matchData && (matchData.counts.subject_excluded || 0) > 0"
        type="info"
        show-icon
        :closable="false"
        :title="`已按高校科研团队身份自动过滤 ${matchData.counts.subject_excluded} 条仅限企业申报政策。`"
      />

      <el-alert
        v-if="matchData && !includeClosed && matchData.counts.closed_excluded > 0"
        type="info"
        show-icon
        :closable="false"
        :title="`已按当前基准日自动隐藏 ${matchData.counts.closed_excluded} 条已截止 / 未生效 / 非现行政策；如需核查历史政策，可开启「含已截止 / 未生效政策」开关（关闭项封顶较低相关）。`"
      />

      <!-- 结果列表 -->
      <div v-loading="loading" class="results-wrap">
        <el-empty
          v-if="!loading && matchData && matchData.items.length === 0"
          description="当前筛选条件下暂无匹配政策，可尝试展开已截止政策、清空关键词或调整主体画像。"
        >
          <el-button v-if="!includeClosed" type="primary" @click="includeClosed = true; fetchMatches()">
            展开已截止 / 未生效政策
          </el-button>
          <el-button @click="router.push('/enterprises')">调整主体画像</el-button>
        </el-empty>

        <template v-else-if="matchData">
          <MatchTier
            v-if="strongItems.length"
            tier="strong"
            title="强相关"
            threshold-label="相关性分值 ≥ 0.70 且窗口有效"
            :items="strongItems"
            :as-of="matchData.as_of"
          />
          <MatchTier
            v-if="possibleItems.length"
            tier="possible"
            title="可能相关"
            threshold-label="相关性分值 0.40–0.69 且窗口有效"
            :items="possibleItems"
            :as-of="matchData.as_of"
          />
          <MatchTier
            v-if="lowItems.length"
            tier="low"
            title="较低相关"
            threshold-label="分值 < 0.40 或窗口已关闭封顶"
            :items="lowItems"
            :as-of="matchData.as_of"
          />
        </template>
      </div>
    </template>

    <div class="disclaimer-bar">
      免责说明：本页仅基于主体轻量画像与政策公开元数据/正文执行确定性相关性筛选，不构成申报资格认定，不承诺申报通过，也不替代官方审核；「正文待补充（仅外链）」政策仅展示元数据匹配结果，不生成自动解读。
    </div>

    <el-dialog
      v-model="exportDialogVisible"
      title="自定义批量导出范围"
      width="520px"
      :close-on-click-modal="false"
      destroy-on-close
    >
      <div class="export-dialog-body">
        <div class="export-field">
          <div class="export-label">窗口口径</div>
          <el-checkbox v-model="exportApplicableOnly">
            仅导出有效期内可申请政策（自动剔除已截止、已过期、未生效及非现行政策）
          </el-checkbox>
        </div>
        <div class="export-field">
          <div class="export-label">包含匹配档位（至少勾选 1 项）</div>
          <div class="export-tier-checks">
            <el-checkbox v-model="exportTierStrong">强相关</el-checkbox>
            <el-checkbox v-model="exportTierPossible">可能相关</el-checkbox>
            <el-checkbox v-model="exportTierLow">较低相关</el-checkbox>
          </div>
        </div>
        <div class="export-meta-box">
          <div>导出基准日：<strong>{{ asOf }}</strong></div>
          <div v-if="keyword.trim()">当前关键词筛选：<strong>{{ keyword.trim() }}</strong></div>
          <div>
            预计导出约 <strong>{{ estimatedExportCount }}</strong> 篇（以服务端实时窗口校验为准）
          </div>
        </div>
      </div>
      <template #footer>
        <el-button @click="exportDialogVisible = false">取消</el-button>
        <el-button
          :loading="exporting"
          :disabled="exportSelectedTiers.length === 0"
          @click="runBatchExport('csv', exportApplicableOnly, exportSelectedTiers)"
        >
          导出 Excel（.csv）
        </el-button>
        <el-button
          type="primary"
          :loading="exporting"
          :disabled="exportSelectedTiers.length === 0"
          @click="runBatchExport('docx', exportApplicableOnly, exportSelectedTiers)"
        >
          导出 Word（.docx）
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.matches-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.page-head h2 {
  margin: 0;
  font-size: 20px;
  color: var(--navy);
}

.page-head p {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--mut);
}

.head-actions {
  display: flex;
  gap: 8px;
  align-items: center;
}

.state-card,
.profile-bar,
.filter-card {
  border-radius: 12px;
}

.profile-summary-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.summary-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ent-title {
  font-size: 15px;
  font-weight: 800;
  color: var(--navy);
}

.summary-right {
  font-size: 12px;
  color: var(--mut);
  display: flex;
  align-items: center;
  gap: 6px;
}

.dot {
  color: #cbd5e1;
}

.summary-tags {
  margin-top: 10px;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.mini-label {
  font-size: 12px;
  color: var(--mut);
  font-weight: 600;
}

.mini-label.gap {
  margin-left: 10px;
}

.mini-hint {
  font-size: 12px;
  color: var(--amber);
}

.tier-pills {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

.pill-card {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 12px 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  cursor: pointer;
  transition: all 0.15s;
}

.pill-card:hover {
  border-color: #93c5fd;
}

.pill-card.active {
  border-color: var(--blue);
  background: var(--blue-soft);
}

.pill-label {
  font-size: 12.5px;
  color: var(--txt-sec);
  font-weight: 600;
}

.pill-num {
  font-size: 22px;
  font-weight: 800;
  color: var(--navy);
}

.pill-card.strong .pill-num {
  color: var(--green);
}

.pill-card.possible .pill-num {
  color: var(--amber);
}

.pill-card.low .pill-num {
  color: var(--mut);
}

.filter-row {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}

.filter-group {
  display: flex;
  align-items: center;
  gap: 8px;
}

.f-label {
  font-size: 12.5px;
  color: var(--txt-sec);
  font-weight: 600;
}

.filter-spacer {
  flex: 1;
}

.results-wrap {
  display: flex;
  flex-direction: column;
  gap: 18px;
  min-height: 120px;
}

.disclaimer-bar {
  padding: 10px 14px;
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--line);
  border-radius: 10px;
  font-size: 12px;
  color: var(--mut);
  line-height: 1.6;
}

.export-dialog-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.export-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.export-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--navy);
}

.export-tier-checks {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
}

.export-meta-box {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--line);
  font-size: 12.5px;
  color: var(--mut);
}

@media (max-width: 1000px) {
  .tier-pills {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
