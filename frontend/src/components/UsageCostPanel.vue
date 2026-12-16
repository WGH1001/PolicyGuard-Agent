<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index'
import { authApi, platformApi } from '@/api'
import {
  formatCompactTokens,
  type LlmUsageLogItemOut,
  type LlmUsageSummaryOut,
  type TenantOut,
} from '@/api/types'
import { useAuthStore } from '@/stores/auth'

defineOptions({ name: 'UsageCostPanel' })

const authStore = useAuthStore()

const daysFilter = ref<number>(30)
const scopeFilter = ref<'all' | 'tenant'>('all')
const tenantIdFilter = ref<number | undefined>(undefined)
const moduleFilter = ref<string>('')
const loading = ref(false)
const logsLoading = ref(false)
const exporting = ref(false)
const forbidden = ref(false)
const summary = ref<LlmUsageSummaryOut | null>(null)
const logs = ref<LlmUsageLogItemOut[]>([])
const logsTotal = ref(0)
const page = ref(1)
const pageSize = ref(10)
const tenantOptions = ref<TenantOut[]>([])

const MODULE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: '', label: '全部模块' },
  { value: 'interpretation', label: '五段式政策解读' },
  { value: 'qa', label: '可溯源政策问答' },
  { value: 'enterprise_intake', label: '企业智能建档' },
  { value: 'policy_discovery', label: 'AI 政策发现' },
  { value: 'other', label: '其他模块' },
]

function displayCost(
  cost?: string | null,
  exact?: string | null,
  currency = 'CNY',
): string {
  const sym = currency.toUpperCase() === 'CNY' ? '¥' : `${currency} `
  if (cost === null || cost === undefined || cost === '') return '未配单价'
  const cNum = Number(cost)
  if (cNum === 0 && exact && Number(exact) > 0) {
    return `${sym}${exact}`
  }
  return `${sym}${cost}`
}

function ratioPct(part: number, total: number): number {
  if (!total || total <= 0 || !part || part <= 0) return 0
  return Math.min(100, Math.round((part / total) * 1000) / 10)
}

function formatUtcTime(iso?: string | null): string {
  if (!iso) return '—'
  return iso.replace('T', ' ').slice(0, 19)
}

const maxDayTokens = computed<number>(() => {
  const rows = summary.value?.daily_trend || []
  if (rows.length === 0) return 1
  return Math.max(1, ...rows.map((r) => r.total_tokens || 0))
})

function buildQueryParams() {
  return {
    days: daysFilter.value,
    scope: scopeFilter.value,
    tenant_id: scopeFilter.value === 'all' ? tenantIdFilter.value : undefined,
    module: moduleFilter.value || undefined,
  }
}

async function fetchTenants(): Promise<void> {
  if (!authStore.isAdmin) return
  try {
    tenantOptions.value = await authApi.listTenants()
  } catch {
    // 忽略租户列表加载失败
  }
}

async function fetchLogs(): Promise<void> {
  if (!authStore.isAdmin) return
  logsLoading.value = true
  try {
    const res = await platformApi.getLlmUsageLogs({
      ...buildQueryParams(),
      page: page.value,
      page_size: pageSize.value,
    })
    logs.value = res.items
    logsTotal.value = res.total
  } catch (err: unknown) {
    const status = (err as { response?: { status?: number } })?.response?.status
    if (status === 403) forbidden.value = true
  } finally {
    logsLoading.value = false
  }
}

async function fetchSummary(): Promise<void> {
  if (!authStore.isAdmin) {
    forbidden.value = true
    return
  }
  loading.value = true
  forbidden.value = false
  try {
    summary.value = await platformApi.getLlmUsageSummary(buildQueryParams())
  } catch (err: unknown) {
    const status = (err as { response?: { status?: number } })?.response?.status
    if (status === 403) {
      forbidden.value = true
    }
  } finally {
    loading.value = false
  }
}

function handleFilterChange(): void {
  if (scopeFilter.value === 'tenant') {
    tenantIdFilter.value = undefined
  }
  page.value = 1
  void fetchSummary()
  void fetchLogs()
}

function handlePageChange(nextPage: number): void {
  page.value = nextPage
  void fetchLogs()
}

async function handleExportCsv(): Promise<void> {
  if (!authStore.isAdmin || exporting.value) return
  exporting.value = true
  try {
    const fn = await platformApi.exportLlmUsageCsv(buildQueryParams())
    ElMessage.success(`已导出用量明细：${fn}`)
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '导出失败')
  } finally {
    exporting.value = false
  }
}

defineExpose({ refresh: handleFilterChange })

onMounted(() => {
  if (authStore.isAdmin) {
    void fetchTenants()
    void fetchSummary()
    void fetchLogs()
  } else {
    forbidden.value = true
  }
})
</script>

<template>
  <div v-if="forbidden || !authStore.isAdmin" class="usage-forbidden-box">
    <div class="uf-badge">ADMIN ONLY · 权限隔离</div>
    <h3>Token 用量与参考成本仅管理员可见</h3>
    <p>
      当前登录账号（{{ authStore.user?.username }}）为非管理员角色；
      全租户消耗统计、单价口径与明细导出仅向系统管理员开放。
    </p>
  </div>

  <div v-else v-loading="loading" class="usage-panel">
    <div class="up-hd">
      <div class="up-hd-title">
        <h3>全链路 Token 用量与参考成本统计</h3>
        <p>覆盖五段式政策解读、可溯源政策问答与企业智能建档 3 条业务链路（探针与 0-Token 拦截不计入）。</p>
      </div>
      <div class="up-filters">
        <el-radio-group v-model="daysFilter" size="small" @change="handleFilterChange">
          <el-radio-button :value="7">近 7 天</el-radio-button>
          <el-radio-button :value="30">近 30 天</el-radio-button>
          <el-radio-button :value="0">全部</el-radio-button>
        </el-radio-group>

        <el-radio-group v-model="scopeFilter" size="small" @change="handleFilterChange">
          <el-radio-button value="all">全部租户汇总</el-radio-button>
          <el-radio-button value="tenant">本租户</el-radio-button>
        </el-radio-group>

        <el-select
          v-if="scopeFilter === 'all' && tenantOptions.length > 0"
          v-model="tenantIdFilter"
          size="small"
          clearable
          class="up-tenant-select"
          placeholder="筛选单租户"
          @change="handleFilterChange"
        >
          <el-option
            v-for="t in tenantOptions"
            :key="t.id"
            :label="t.name"
            :value="t.id"
          />
        </el-select>

        <el-select
          v-model="moduleFilter"
          size="small"
          class="up-mod-select"
          placeholder="功能模块"
          @change="handleFilterChange"
        >
          <el-option
            v-for="opt in MODULE_OPTIONS"
            :key="opt.value"
            :label="opt.label"
            :value="opt.value"
          />
        </el-select>

        <el-button size="small" @click="handleFilterChange">刷新</el-button>
        <el-button
          size="small"
          type="primary"
          :loading="exporting"
          @click="handleExportCsv"
        >
          导出用量 CSV
        </el-button>
      </div>
    </div>

    <div class="up-disclaimer">
      {{ summary?.pricing_disclaimer || '费用基于 config/models.yaml 公开或内部参考单价估算，未配置单价的模型仅统计 Token，实际以网关账单为准。' }}
    </div>

    <!-- 顶部 4 张 KPI 卡片 -->
    <div class="up-kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">总调用次数</div>
        <div class="kpi-value mono-num">{{ summary?.total_calls ?? 0 }}</div>
        <div class="kpi-sub mono-num">
          已计价 {{ summary?.priced_calls ?? 0 }} · 未配单价 {{ summary?.unpriced_calls ?? 0 }}
        </div>
      </div>

      <div class="kpi-card">
        <div class="kpi-label">累计消耗 Tokens</div>
        <div class="kpi-value mono-num">{{ formatCompactTokens(summary?.total_tokens ?? 0) }}</div>
        <div class="kpi-sub mono-num">
          输入 {{ formatCompactTokens(summary?.prompt_tokens ?? 0) }} / 输出 {{ formatCompactTokens(summary?.completion_tokens ?? 0) }}
        </div>
      </div>

      <div class="kpi-card">
        <div class="kpi-label">参考估算总成本</div>
        <div class="kpi-value mono-num kpi-cost">
          {{ displayCost(summary?.estimated_cost, summary?.estimated_cost_exact, summary?.currency) }}
        </div>
        <div class="kpi-sub mono-num">
          <template v-if="summary?.estimated_cost_exact">
            精确值 ¥{{ summary.estimated_cost_exact }}（仅含已定价调用）
          </template>
          <template v-else>当前区间暂无已配置单价的调用</template>
        </div>
      </div>

      <div class="kpi-card">
        <div class="kpi-label">未定价 / 估算 Token 调用</div>
        <div class="kpi-value mono-num">
          {{ summary?.unpriced_calls ?? 0 }} / {{ summary?.estimated_token_calls ?? 0 }}
        </div>
        <div class="kpi-sub">未定价仅计 Token，绝不虚报 0 元</div>
      </div>
    </div>

    <!-- 分栏：按租户排行 & 按功能模块分布 -->
    <div class="up-two-col">
      <section class="up-section">
        <div class="sec-hd">
          <h4>按租户消耗排行</h4>
          <span class="sec-tag">{{ scopeFilter === 'all' ? '全租户' : '本租户' }}</span>
        </div>
        <div v-if="(summary?.by_tenant?.length ?? 0) > 0" class="table-scroll">
          <table class="mini-table">
            <thead>
              <tr>
                <th>租户名称</th>
                <th class="num-col">调用</th>
                <th class="num-col">Tokens</th>
                <th class="num-col">参考费用</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="t in summary?.by_tenant" :key="t.tenant_id">
                <td>
                  <div class="cell-strong">{{ t.tenant_name }}</div>
                  <div class="bar-track">
                    <div
                      class="bar-fill"
                      :style="{ width: `${ratioPct(t.total_tokens, summary?.total_tokens ?? 0)}%` }"
                    />
                  </div>
                </td>
                <td class="num-col mono-num">{{ t.calls }}</td>
                <td class="num-col mono-num">{{ formatCompactTokens(t.total_tokens) }}</td>
                <td class="num-col mono-num">
                  {{ displayCost(t.estimated_cost, t.estimated_cost_exact, summary?.currency) }}
                  <span v-if="t.unpriced_calls > 0" class="unpriced-dot" :title="`含 ${t.unpriced_calls} 次未配单价调用`">*</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <el-empty v-else :image-size="56" description="暂无租户用量记录" />
      </section>

      <section class="up-section">
        <div class="sec-hd">
          <h4>按功能模块分布</h4>
          <span class="sec-tag">{{ summary?.by_module?.length ?? 0 }} 个模块</span>
        </div>
        <div v-if="(summary?.by_module?.length ?? 0) > 0" class="table-scroll">
          <table class="mini-table">
            <thead>
              <tr>
                <th>功能模块</th>
                <th class="num-col">调用</th>
                <th class="num-col">Tokens</th>
                <th class="num-col">参考费用</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="m in summary?.by_module" :key="m.module">
                <td>
                  <div class="cell-strong">{{ m.module_label }}</div>
                  <div class="bar-track">
                    <div
                      class="bar-fill mod"
                      :style="{ width: `${ratioPct(m.total_tokens, summary?.total_tokens ?? 0)}%` }"
                    />
                  </div>
                </td>
                <td class="num-col mono-num">{{ m.calls }}</td>
                <td class="num-col mono-num">{{ formatCompactTokens(m.total_tokens) }}</td>
                <td class="num-col mono-num">
                  {{ displayCost(m.estimated_cost, m.estimated_cost_exact, summary?.currency) }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <el-empty v-else :image-size="56" description="暂无模块用量记录" />
      </section>
    </div>

    <!-- 按模型明细与生效参考单价 -->
    <section class="up-section">
      <div class="sec-hd">
        <h4>按模型明细与生效参考单价（单位：元 / 千 Tokens）</h4>
      </div>
      <div v-if="(summary?.by_model?.length ?? 0) > 0" class="table-scroll">
        <table class="mini-table wide-table">
          <thead>
            <tr>
              <th>模型名称</th>
              <th class="num-col">调用次数</th>
              <th class="num-col">输入 Tokens</th>
              <th class="num-col">输出 Tokens</th>
              <th class="num-col">总 Tokens</th>
              <th class="num-col">参考单价（输入 / 输出）</th>
              <th class="num-col">参考费用</th>
              <th>计价状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="md in summary?.by_model" :key="md.model_name">
              <td class="mono-num cell-strong">{{ md.model_name }}</td>
              <td class="num-col mono-num">{{ md.calls }}</td>
              <td class="num-col mono-num">{{ md.prompt_tokens.toLocaleString('zh-CN') }}</td>
              <td class="num-col mono-num">{{ md.completion_tokens.toLocaleString('zh-CN') }}</td>
              <td class="num-col mono-num">{{ md.total_tokens.toLocaleString('zh-CN') }}</td>
              <td class="num-col mono-num">
                <template v-if="md.unit_prompt_price !== null && md.unit_prompt_price !== undefined">
                  {{ md.unit_prompt_price }} / {{ md.unit_completion_price ?? '0' }}
                </template>
                <span v-else class="muted-txt">—</span>
              </td>
              <td class="num-col mono-num">
                {{ displayCost(md.estimated_cost, md.estimated_cost_exact, md.currency) }}
              </td>
              <td>
                <el-tag
                  size="small"
                  :type="md.priced_calls > 0 && md.unpriced_calls === 0 ? 'success' : md.unpriced_calls > 0 && md.priced_calls > 0 ? 'warning' : 'info'"
                  effect="plain"
                >
                  {{ md.priced_calls > 0 && md.unpriced_calls === 0 ? '已匹配单价' : md.unpriced_calls > 0 && md.priced_calls > 0 ? '部分未定价' : '未配置单价' }}
                </el-tag>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <el-empty v-else :image-size="56" description="暂无模型调用明细" />
    </section>

    <!-- 按日消耗趋势 -->
    <section class="up-section">
      <div class="sec-hd">
        <h4>按日消耗趋势（UTC 日期）</h4>
      </div>
      <div v-if="(summary?.daily_trend?.length ?? 0) > 0" class="daily-list">
        <div v-for="d in summary?.daily_trend" :key="d.date" class="daily-row">
          <span class="daily-date mono-num">{{ d.date }}</span>
          <div class="daily-bar-wrap">
            <div
              class="daily-bar"
              :style="{ width: `${Math.max(2, Math.round((d.total_tokens / maxDayTokens) * 100))}%` }"
            />
          </div>
          <span class="daily-stat mono-num">
            {{ formatCompactTokens(d.total_tokens) }} · {{ d.calls }} 次 · {{ displayCost(d.estimated_cost, d.estimated_cost_exact, summary?.currency) }}
          </span>
        </div>
      </div>
      <el-empty v-else :image-size="56" description="当前筛选区间暂无按日用量数据" />
    </section>

    <!-- 最近调用明细分页表（零敏感明文） -->
    <section class="up-section" v-loading="logsLoading">
      <div class="sec-hd">
        <h4>调用明细流水（仅统计元数据，零文本明文）</h4>
        <span class="sec-tag">共 {{ logsTotal }} 条</span>
      </div>
      <el-table :data="logs" size="small" stripe empty-text="暂无调用明细记录">
        <el-table-column label="时间 (UTC)" width="156">
          <template #default="{ row }">
            <span class="mono-num">{{ formatUtcTime(row.created_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="tenant_name" label="租户" min-width="110" show-overflow-tooltip />
        <el-table-column prop="module_label" label="模块" width="124" />
        <el-table-column label="对象标识" width="130" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono-num">{{ row.target_id || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="model_name" label="模型" min-width="150" show-overflow-tooltip />
        <el-table-column label="输入 / 输出 / 总计" width="160" align="right">
          <template #default="{ row }">
            <span class="mono-num">
              {{ row.prompt_tokens }} / {{ row.completion_tokens }} / <b>{{ row.total_tokens }}</b>
            </span>
          </template>
        </el-table-column>
        <el-table-column label="估算成本" width="110" align="right">
          <template #default="{ row }">
            <span class="mono-num">
              {{ row.pricing_matched && row.estimated_cost ? `¥${row.estimated_cost}` : '未配单价' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="94">
          <template #default="{ row }">
            <el-tag size="small" :type="row.pricing_matched ? 'success' : 'info'" effect="plain">
              {{ row.usage_estimated ? '估算' : row.pricing_matched ? '已计价' : '仅Token' }}
            </el-tag>
          </template>
        </el-table-column>
      </el-table>
      <div v-if="logsTotal > pageSize" class="up-pager">
        <el-pagination
          background
          layout="prev, pager, next, total"
          :current-page="page"
          :page-size="pageSize"
          :total="logsTotal"
          @current-change="handlePageChange"
        />
      </div>
    </section>
  </div>
</template>

<style scoped>
.usage-forbidden-box {
  padding: 56px 24px;
  text-align: center;
  background: var(--header-pill-bg);
  border: 1px dashed var(--line);
  border-radius: 10px;
  margin: 12px 0;
}

.uf-badge {
  display: inline-block;
  padding: 3px 10px;
  border-radius: 4px;
  background: var(--red-soft);
  color: var(--red);
  font-size: 11px;
  font-weight: 800;
  margin-bottom: 10px;
}

.usage-forbidden-box h3 {
  font-size: 18px;
  font-weight: 900;
  color: var(--navy);
  margin-bottom: 6px;
}

.usage-forbidden-box p {
  font-size: 13px;
  color: var(--txt-sec);
  max-width: 520px;
  margin: 0 auto;
}

.usage-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.up-hd {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--line);
}

.up-hd-title h3 {
  font-size: 16px;
  font-weight: 900;
  color: var(--navy);
  margin: 0;
}

.up-hd-title p {
  font-size: 12.5px;
  color: var(--txt-sec);
  margin: 3px 0 0;
}

.up-filters {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}

.up-tenant-select,
.up-mod-select {
  width: 150px;
}

.up-disclaimer {
  padding: 8px 12px;
  border-radius: 6px;
  background: var(--blue-soft);
  border: 1px solid var(--line);
  color: var(--blue);
  font-size: 12px;
  line-height: 1.5;
}

.up-kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

.kpi-card {
  padding: 14px 16px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--header-pill-bg);
  min-width: 0;
}

.kpi-label {
  font-size: 12px;
  color: var(--txt-sec);
  font-weight: 700;
}

.kpi-value {
  font-size: 22px;
  font-weight: 900;
  color: var(--navy);
  margin-top: 4px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kpi-cost {
  color: var(--blue);
}

.kpi-sub {
  margin-top: 4px;
  font-size: 11.5px;
  color: var(--mut);
}

.up-two-col {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.up-section {
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 14px 16px;
  background: var(--card);
  min-width: 0;
}

.sec-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
  gap: 8px;
}

.sec-hd h4 {
  font-size: 13.5px;
  font-weight: 800;
  color: var(--navy);
  margin: 0;
}

.sec-tag {
  font-size: 11.5px;
  color: var(--mut);
  background: var(--header-pill-bg);
  padding: 2px 8px;
  border-radius: 4px;
}

.table-scroll {
  width: 100%;
  overflow-x: auto;
}

.mini-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}

.wide-table {
  min-width: 720px;
}

.mini-table th,
.mini-table td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--line);
  text-align: left;
  vertical-align: middle;
  color: var(--txt);
}

.mini-table th {
  background: var(--header-pill-bg);
  color: var(--txt-sec);
  font-weight: 700;
  white-space: nowrap;
}

.num-col {
  text-align: right !important;
  white-space: nowrap;
}

.cell-strong {
  font-weight: 700;
  color: var(--navy);
}

.bar-track {
  margin-top: 4px;
  height: 4px;
  border-radius: 999px;
  background: var(--line);
  overflow: hidden;
  min-width: 80px;
}

.bar-fill {
  height: 100%;
  background: var(--blue);
  border-radius: 999px;
}

.bar-fill.mod {
  background: var(--green);
}

.unpriced-dot {
  color: var(--orange);
  font-weight: 900;
  margin-left: 2px;
}

.muted-txt {
  color: var(--mut);
}

.daily-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.daily-row {
  display: grid;
  grid-template-columns: 92px 1fr auto;
  align-items: center;
  gap: 10px;
  font-size: 12px;
}

.daily-date {
  color: var(--txt-sec);
  font-weight: 700;
}

.daily-bar-wrap {
  height: 8px;
  border-radius: 999px;
  background: var(--header-pill-bg);
  overflow: hidden;
}

.daily-bar {
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, var(--blue), var(--indigo));
}

.daily-stat {
  color: var(--navy);
  white-space: nowrap;
}

.mono-num {
  font-family: "JetBrains Mono", Consolas, "Courier New", monospace;
  font-variant-numeric: tabular-nums;
}

.up-pager {
  margin-top: 12px;
  display: flex;
  justify-content: flex-end;
}

@media (max-width: 1100px) {
  .up-kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .up-two-col {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 768px) {
  .up-filters {
    width: 100%;
  }
  .up-tenant-select,
  .up-mod-select {
    width: 100%;
  }
  .up-kpi-grid {
    grid-template-columns: 1fr;
  }
  .up-section {
    padding: 12px;
  }
  .daily-row {
    grid-template-columns: 82px 1fr;
  }
  .daily-stat {
    grid-column: 1 / -1;
    color: var(--txt-sec);
    font-size: 11.5px;
  }
}
</style>
