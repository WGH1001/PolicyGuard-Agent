<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { auditApi } from '@/api'
import type { AuditLogOut, TrafficLogItem, TrafficLogSummary } from '@/api/types'
import { getRoleLabel, useAuthStore } from '@/stores/auth'

const router = useRouter()
const authStore = useAuthStore()

const activeSection = ref<'audit' | 'traffic'>('audit')

// ── 业务审计（4 类） ────────────────────────────────────────────────────────
const categoryFilter = ref<string>('all')
const userNameFilter = ref<string>('')
const actionFilter = ref<string>('')
const tenantIdFilter = ref<number | null>(null)
const dateFromFilter = ref<string>('')
const dateToFilter = ref<string>('')
const currentPage = ref<number>(1)
const pageSize = ref<number>(20)

const total = ref<number>(0)
const logs = ref<AuditLogOut[]>([])
const loading = ref<boolean>(false)
const exportLoading = ref<boolean>(false)

const CATEGORY_TABS = [
  { key: 'all', label: '全部业务审计' },
  { key: 'user_operation', label: '用户操作' },
  { key: 'permission_change', label: '权限分配' },
  { key: 'approval_action', label: '行为审批' },
  { key: 'other_feature', label: '其他功能' },
]

const CATEGORY_META: Record<string, { label: string; type: 'info' | 'warning' | 'success' | 'primary' }> = {
  user_operation: { label: '用户操作', type: 'primary' },
  permission_change: { label: '权限分配', type: 'warning' },
  approval_action: { label: '行为审批', type: 'success' },
  other_feature: { label: '其他功能', type: 'info' },
}

const ACTION_LABELS: Record<string, string> = {
  login: '用户登录',
  logout: '退出登录',
  change_password: '修改密码',
  create_user: '创建账号',
  update_user: '编辑账号',
  reset_password: '重置密码',
  update_branding: '更新品牌配置',
  update_security_policy: '更新安全策略',
  enterprise_create: '新建主体档案',
  enterprise_update: '编辑主体档案',
  enterprise_activate: '切换激活主体',
  enterprise_archive: '归档主体档案',
  enterprise_smart_intake: '主体智能建档',
  profile_confirm: '确认主体画像',
  policy_match_refresh: '重算匹配快照',
  matches_batch_export: '批量导出匹配政策',
  policy_import: '手动导入政策',
  policy_backfill_full_text: '补齐政策正文',
  policy_update_checked: '检测官网更新',
  policy_update_detected: '发现官网新版政策',
  policy_status_update: '更新政策状态',
  interpretation_generate: '生成政策解读',
  review_decide: '人工复核审批',
  self_check_submit: '提交适用条件自评',
  qa_ask: '政策问答提问',
  qa_citation_filtered: '问答引文过滤',
  qa_record_delete: '撤回问答记录',
  qa_session_clear: '清空问答对话',
  qa_session_delete: '删除问答会话',
  watchlist_add: '认领关注台账',
  watchlist_update: '更新关注台账',
  calendar_sync: '同步申报日历',
  policy_discovery_patrol: '执行栏目巡检',
  policy_discovery_ai_search: '执行 AI 政策发现',
  policy_discovery_import: '候选政策入库',
  policy_discovery_unblock: '撤回不再推荐',
  llm_pricing_upsert: '更新模型参考单价',
  llm_pricing_delete: '恢复默认模型单价',
  dictionary_create: '新增租户字典项',
  dictionary_update: '编辑租户字典项',
  dictionary_toggle: '切换字典项状态',
}

const DETAIL_KEY_LABELS: Record<string, string> = {
  format: '格式',
  as_of: '基准日',
  applicable_only: '仅有效期内',
  tiers: '匹配档位',
  count: '数量',
  total: '总数',
  status: '状态',
  action: '动作',
  reason: '原因',
  policy_id: '政策编号',
  enterprise_id: '主体编号',
  session_id: '会话编号',
  record_id: '记录编号',
  deleted_records: '删除记录数',
  removed_attachments: '清理附件数',
  raw_count: '原引文数',
  kept_count: '保留引文数',
  errors: '异常项',
  role: '角色',
  username: '账号',
  model_name: '模型',
}

function actionLabel(action?: string | null): string {
  const key = (action || '').trim()
  if (!key) return '-'
  return ACTION_LABELS[key] || key
}

function formatAuditDetail(detail?: string | null): string {
  const raw = (detail || '').trim()
  if (!raw) return '-'

  // 1. JSON 对象摘要
  if (raw.startsWith('{') && raw.endsWith('}')) {
    try {
      const obj = JSON.parse(raw) as Record<string, unknown>
      if (obj && typeof obj === 'object' && !Array.isArray(obj)) {
        const parts: string[] = []
        for (const [k, v] of Object.entries(obj)) {
          if (v === null || v === undefined || v === '') continue
          const label = DETAIL_KEY_LABELS[k] || k
          let valStr: string
          if (typeof v === 'boolean') {
            valStr = v ? '是' : '否'
          } else if (Array.isArray(v)) {
            valStr = v.length > 0 ? v.map((x) => String(x)).join('、') : '无'
          } else if (typeof v === 'object') {
            valStr = JSON.stringify(v)
          } else {
            valStr = String(v)
          }
          parts.push(`${label}: ${valStr}`)
          if (parts.length >= 5) break
        }
        if (parts.length > 0) return parts.join(' · ')
      }
    } catch {
      // 忽略 JSON 解析失败，回落 k=v 或原文
    }
  }

  // 2. key=value 逗号/分号串联摘要
  if (raw.includes('=')) {
    const tokens = raw.split(/\s*[,;]\s*/).filter(Boolean)
    const pairs: string[] = []
    for (const token of tokens) {
      const idx = token.indexOf('=')
      if (idx <= 0) continue
      const k = token.slice(0, idx).trim()
      const v = token.slice(idx + 1).trim()
      if (!k || !v) continue
      const label = DETAIL_KEY_LABELS[k] || k
      const niceVal = v === 'True' || v === 'true' ? '是' : v === 'False' || v === 'false' ? '否' : v
      pairs.push(`${label}: ${niceVal}`)
      if (pairs.length >= 5) break
    }
    if (pairs.length >= 2) return pairs.join(' · ')
  }

  return raw
}

// ── API 流量日志 ────────────────────────────────────────────────────────────
const trafficMethodFilter = ref<string>('')
const trafficPathFilter = ref<string>('')
const trafficStatusFilter = ref<string>('')
const trafficTenantFilter = ref<number | null>(null)
const trafficDateFrom = ref<string>('')
const trafficDateTo = ref<string>('')
const trafficPage = ref<number>(1)
const trafficPageSize = ref<number>(20)

const trafficTotal = ref<number>(0)
const trafficLogs = ref<TrafficLogItem[]>([])
const trafficSummary = ref<TrafficLogSummary>({
  total_requests: 0,
  error_requests: 0,
  avg_latency_ms: 0,
  total_response_bytes: 0,
})
const trafficLoading = ref<boolean>(false)
const trafficExportLoading = ref<boolean>(false)

function getTenantName(tid?: number | null): string {
  return authStore.getTenantName(tid)
}

function categoryLabel(cat?: string | null): string {
  if (!cat) return '用户操作'
  return CATEGORY_META[cat]?.label || cat
}

function categoryTagType(cat?: string | null): 'info' | 'warning' | 'success' | 'primary' {
  if (!cat) return 'primary'
  return CATEGORY_META[cat]?.type || 'info'
}

function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function statusTagType(code: number): 'success' | 'warning' | 'danger' | 'info' {
  if (code >= 500) return 'danger'
  if (code >= 400) return 'warning'
  if (code >= 200 && code < 300) return 'success'
  return 'info'
}

function formatIsoTime(iso?: string | null): string {
  if (!iso) return '-'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) {
    return iso.slice(5, 19).replace('T', ' ')
  }
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  const hh = String(d.getHours()).padStart(2, '0')
  const mi = String(d.getMinutes()).padStart(2, '0')
  const ss = String(d.getSeconds()).padStart(2, '0')
  return `${mm}-${dd} ${hh}:${mi}:${ss}`
}

async function fetchAuditLogs(): Promise<void> {
  if (!authStore.isAdmin) return
  loading.value = true
  try {
    const res = await auditApi.listLogs({
      user_name: userNameFilter.value.trim() || undefined,
      action: actionFilter.value.trim() || undefined,
      category: categoryFilter.value === 'all' ? undefined : categoryFilter.value,
      tenant_id: tenantIdFilter.value != null ? tenantIdFilter.value : undefined,
      page: currentPage.value,
      page_size: pageSize.value,
    })
    total.value = res.total
    logs.value = res.items || []
  } catch (err: unknown) {
    const axiosErr = err as { response?: { status?: number; data?: { detail?: string } }; message?: string }
    const status = axiosErr?.response?.status
    if (status !== 403) {
      const detail = axiosErr?.response?.data?.detail || axiosErr?.message || '获取安全审计日志失败'
      ElMessage.error(String(detail))
    }
  } finally {
    loading.value = false
  }
}

async function fetchTrafficLogs(): Promise<void> {
  if (!authStore.isAdmin) return
  trafficLoading.value = true
  try {
    const parsedStatus = trafficStatusFilter.value.trim() ? Number(trafficStatusFilter.value.trim()) : undefined
    const res = await auditApi.listTrafficLogs({
      method: trafficMethodFilter.value || undefined,
      path_prefix: trafficPathFilter.value.trim() || undefined,
      status_code: parsedStatus && Number.isFinite(parsedStatus) ? parsedStatus : undefined,
      tenant_id: trafficTenantFilter.value != null ? trafficTenantFilter.value : undefined,
      date_from: trafficDateFrom.value.trim() || undefined,
      date_to: trafficDateTo.value.trim() || undefined,
      page: trafficPage.value,
      page_size: trafficPageSize.value,
    })
    trafficTotal.value = res.total
    trafficSummary.value = res.summary
    trafficLogs.value = res.items || []
  } catch (err: unknown) {
    const axiosErr = err as { response?: { status?: number; data?: { detail?: string } }; message?: string }
    if (axiosErr?.response?.status !== 403) {
      ElMessage.error(String(axiosErr?.response?.data?.detail || axiosErr?.message || '获取流量日志失败'))
    }
  } finally {
    trafficLoading.value = false
  }
}

function handleSearch(): void {
  currentPage.value = 1
  void fetchAuditLogs()
}

function handleCategoryChange(): void {
  currentPage.value = 1
  void fetchAuditLogs()
}

function handleTrafficSearch(): void {
  trafficPage.value = 1
  void fetchTrafficLogs()
}

async function handleExportCsv(): Promise<void> {
  if (!authStore.isAdmin || exportLoading.value) return
  exportLoading.value = true
  try {
    const filename = await auditApi.exportCsv({
      user_name: userNameFilter.value.trim() || undefined,
      action: actionFilter.value.trim() || undefined,
      category: categoryFilter.value === 'all' ? undefined : categoryFilter.value,
      tenant_id: tenantIdFilter.value != null ? tenantIdFilter.value : undefined,
      date_from: dateFromFilter.value.trim() || undefined,
      date_to: dateToFilter.value.trim() || undefined,
    })
    ElMessage.success(`已导出安全审计日志：${filename}`)
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '导出安全审计日志 CSV 失败')
  } finally {
    exportLoading.value = false
  }
}

async function handleExportTrafficCsv(): Promise<void> {
  if (!authStore.isAdmin || trafficExportLoading.value) return
  trafficExportLoading.value = true
  try {
    const parsedStatus = trafficStatusFilter.value.trim() ? Number(trafficStatusFilter.value.trim()) : undefined
    const filename = await auditApi.exportTrafficCsv({
      method: trafficMethodFilter.value || undefined,
      path_prefix: trafficPathFilter.value.trim() || undefined,
      status_code: parsedStatus && Number.isFinite(parsedStatus) ? parsedStatus : undefined,
      tenant_id: trafficTenantFilter.value != null ? trafficTenantFilter.value : undefined,
      date_from: trafficDateFrom.value.trim() || undefined,
      date_to: trafficDateTo.value.trim() || undefined,
    })
    ElMessage.success(`已导出 API 流量日志：${filename}`)
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '导出流量日志 CSV 失败')
  } finally {
    trafficExportLoading.value = false
  }
}

function handlePageChange(page: number): void {
  currentPage.value = page
  void fetchAuditLogs()
}

function handleSizeChange(size: number): void {
  pageSize.value = size
  currentPage.value = 1
  void fetchAuditLogs()
}

function handleTrafficPageChange(page: number): void {
  trafficPage.value = page
  void fetchTrafficLogs()
}

function handleTrafficSizeChange(size: number): void {
  trafficPageSize.value = size
  trafficPage.value = 1
  void fetchTrafficLogs()
}

watch(
  () => tenantIdFilter.value,
  () => {
    currentPage.value = 1
    void fetchAuditLogs()
  },
)

watch(
  () => activeSection.value,
  (sec) => {
    if (sec === 'traffic' && trafficLogs.value.length === 0) {
      void fetchTrafficLogs()
    }
  },
)

onMounted(() => {
  if (authStore.isAdmin) {
    void fetchAuditLogs()
  }
})
</script>

<template>
  <div class="page-container audit-page">
    <!-- 顶部标题 -->
    <div class="page-hd">
      <div>
        <h1>安全审计合规日志</h1>
        <div class="sub">
          企业级操作留痕与安全追踪 · 自动记录全部配置变更、业务操作与登录事件
        </div>
      </div>
    </div>

    <!-- 权限守卫：非 admin 渲染无权限提示页 -->
    <div v-if="!authStore.isAdmin" class="cra-card forbidden-card">
      <el-result
        icon="error"
        title="403 权限不足"
        sub-title="安全审计日志仅限系统管理员（admin）账号访问与检索。当前账号无权查看合规日志。"
      >
        <template #extra>
          <el-button type="primary" @click="router.push('/overview')">
            返回工作台
          </el-button>
        </template>
      </el-result>
    </div>

    <!-- Admin 专属五分类合规日志与 API 流量检索台 -->
    <template v-else>
      <div class="section-switch">
        <el-radio-group v-model="activeSection">
          <el-radio-button value="audit">业务审计日志（4 类）</el-radio-button>
          <el-radio-button value="traffic">API 流量日志</el-radio-button>
        </el-radio-group>
      </div>

      <template v-if="activeSection === 'audit'">
        <div class="category-bar">
          <el-radio-group v-model="categoryFilter" size="small" @change="handleCategoryChange">
            <el-radio-button v-for="tab in CATEGORY_TABS" :key="tab.key" :value="tab.key">
              {{ tab.label }}
            </el-radio-button>
          </el-radio-group>
        </div>

        <!-- 筛选工具条 -->
        <div class="cra-card filter-toolbar">
          <el-input
            v-model="userNameFilter"
            placeholder="过滤操作账号（如 admin / reviewer）…"
            clearable
            style="width: 210px"
            @clear="handleSearch"
            @keyup.enter="handleSearch"
          />

          <el-input
            v-model="actionFilter"
            placeholder="过滤操作类型（如 login / update_branding）…"
            clearable
            style="width: 230px"
            @clear="handleSearch"
            @keyup.enter="handleSearch"
          />

          <el-select
            v-model="tenantIdFilter"
            placeholder="全部部门租户"
            clearable
            style="width: 180px"
          >
            <el-option
              v-for="item in authStore.tenantsList"
              :key="item.id"
              :label="item.label"
              :value="item.id"
            />
          </el-select>

          <el-input
            v-model="dateFromFilter"
            type="date"
            placeholder="起始日期"
            clearable
            style="width: 155px"
          />

          <el-input
            v-model="dateToFilter"
            type="date"
            placeholder="结束日期"
            clearable
            style="width: 155px"
          />

          <el-button type="primary" @click="handleSearch">搜索日志</el-button>
          <el-button :loading="loading" @click="fetchAuditLogs">刷新</el-button>
          <el-button
            type="primary"
            plain
            :loading="exportLoading"
            @click="handleExportCsv"
          >
            导出 CSV
          </el-button>
        </div>

        <!-- 日志表格卡片 -->
        <div class="cra-card table-card">
          <el-table v-loading="loading" :data="logs" stripe style="width: 100%">
            <el-table-column prop="id" label="ID" width="86">
              <template #default="{ row }">
                <span class="mono-id">#{{ row.id }}</span>
              </template>
            </el-table-column>

            <el-table-column label="操作时间" width="140">
              <template #default="{ row }">
                <span class="mono-time">{{ formatIsoTime(row.created_at) }}</span>
              </template>
            </el-table-column>

            <el-table-column label="日志分类" width="96">
              <template #default="{ row }">
                <el-tag :type="categoryTagType(row.category)" size="small" effect="plain">
                  {{ categoryLabel(row.category) }}
                </el-tag>
              </template>
            </el-table-column>

            <el-table-column prop="user_name" label="操作账号" width="100">
              <template #default="{ row }">
                <b>{{ row.user_name }}</b>
              </template>
            </el-table-column>

            <el-table-column label="角色" width="84">
              <template #default="{ row }">
                <el-tag
                  :type="row.role === 'admin' ? 'info' : row.role === 'reviewer' ? 'warning' : 'primary'"
                  size="small"
                  effect="light"
                >
                  {{ getRoleLabel(row.role) }}
                </el-tag>
              </template>
            </el-table-column>

            <el-table-column label="所属租户" width="145">
              <template #default="{ row }">
                <el-tag size="small" effect="plain">{{ getTenantName(row.tenant_id) }}</el-tag>
              </template>
            </el-table-column>

            <el-table-column label="操作类型" min-width="155">
              <template #default="{ row }">
                <el-tooltip :content="row.action || '-'" placement="top">
                  <span class="action-label-chip">{{ actionLabel(row.action) }}</span>
                </el-tooltip>
              </template>
            </el-table-column>

            <el-table-column prop="target" label="目标对象" width="130" show-overflow-tooltip>
              <template #default="{ row }">
                <span class="target-txt">{{ row.target || '-' }}</span>
              </template>
            </el-table-column>

            <el-table-column label="变更摘要详情" min-width="200">
              <template #default="{ row }">
                <el-tooltip
                  v-if="row.detail"
                  :content="row.detail"
                  placement="top"
                  :show-after="250"
                >
                  <span class="detail-truncated">{{ formatAuditDetail(row.detail) }}</span>
                </el-tooltip>
                <span v-else class="detail-truncated">-</span>
              </template>
            </el-table-column>
          </el-table>

          <div class="pagination-bar">
            <el-pagination
              v-model:current-page="currentPage"
              v-model:page-size="pageSize"
              :page-sizes="[10, 20, 50, 100]"
              :total="total"
              layout="total, sizes, prev, pager, next"
              @current-change="handlePageChange"
              @size-change="handleSizeChange"
            />
          </div>
        </div>
      </template>

      <template v-else>
        <div class="traffic-summary-grid">
          <div class="cra-card stat-box">
            <div class="stat-label">总请求数</div>
            <div class="stat-value">{{ trafficSummary.total_requests }}</div>
          </div>
          <div class="cra-card stat-box">
            <div class="stat-label">异常响应（4xx/5xx）</div>
            <div class="stat-value warn">{{ trafficSummary.error_requests }}</div>
          </div>
          <div class="cra-card stat-box">
            <div class="stat-label">平均耗时</div>
            <div class="stat-value">{{ trafficSummary.avg_latency_ms }} ms</div>
          </div>
          <div class="cra-card stat-box">
            <div class="stat-label">累计响应流量</div>
            <div class="stat-value">{{ formatBytes(trafficSummary.total_response_bytes) }}</div>
          </div>
        </div>

        <div class="cra-card filter-toolbar">
          <el-select v-model="trafficMethodFilter" placeholder="全部方法" clearable style="width: 120px">
            <el-option label="GET" value="GET" />
            <el-option label="POST" value="POST" />
            <el-option label="PUT" value="PUT" />
            <el-option label="PATCH" value="PATCH" />
            <el-option label="DELETE" value="DELETE" />
          </el-select>

          <el-input
            v-model="trafficPathFilter"
            placeholder="路径前缀（如 /api/policies）"
            clearable
            style="width: 220px"
            @clear="handleTrafficSearch"
            @keyup.enter="handleTrafficSearch"
          />

          <el-input
            v-model="trafficStatusFilter"
            placeholder="状态码（如 200/422）"
            clearable
            style="width: 170px"
            @clear="handleTrafficSearch"
            @keyup.enter="handleTrafficSearch"
          />

          <el-select v-model="trafficTenantFilter" placeholder="全部租户" clearable style="width: 160px">
            <el-option
              v-for="item in authStore.tenantsList"
              :key="item.id"
              :label="item.label"
              :value="item.id"
            />
          </el-select>

          <el-input v-model="trafficDateFrom" type="date" clearable style="width: 150px" />
          <el-input v-model="trafficDateTo" type="date" clearable style="width: 150px" />

          <el-button type="primary" @click="handleTrafficSearch">查询流量</el-button>
          <el-button :loading="trafficLoading" @click="fetchTrafficLogs">刷新</el-button>
          <el-button
            type="primary"
            plain
            :loading="trafficExportLoading"
            @click="handleExportTrafficCsv"
          >
            导出 CSV
          </el-button>
        </div>

        <div class="cra-card table-card">
          <el-table v-loading="trafficLoading" :data="trafficLogs" stripe style="width: 100%">
            <el-table-column prop="id" label="ID" width="86">
              <template #default="{ row }">
                <span class="mono-id">#{{ row.id }}</span>
              </template>
            </el-table-column>
            <el-table-column label="时间" width="136">
              <template #default="{ row }">
                <span class="mono-time">{{ formatIsoTime(row.created_at) }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="method" label="方法" width="76">
              <template #default="{ row }">
                <el-tag size="small" effect="plain">{{ row.method }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="路径 / 脱敏参数" min-width="220" show-overflow-tooltip>
              <template #default="{ row }">
                <code class="action-code">{{ row.path }}</code>
                <span v-if="row.query_redacted" class="query-txt">?{{ row.query_redacted }}</span>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="74">
              <template #default="{ row }">
                <el-tag :type="statusTagType(row.status_code)" size="small" effect="light">
                  {{ row.status_code }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="耗时" width="80">
              <template #default="{ row }">
                <span class="mono-time">{{ row.latency_ms }} ms</span>
              </template>
            </el-table-column>
            <el-table-column label="响应大小" width="90">
              <template #default="{ row }">
                <span class="mono-time">{{ formatBytes(row.response_bytes) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="来源 IP" width="115">
              <template #default="{ row }">
                <span class="mono-time">{{ row.client_ip_masked || '-' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="账号" width="100">
              <template #default="{ row }">
                <span>{{ row.user_name || '匿名' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="所属租户" width="145">
              <template #default="{ row }">
                <span class="target-txt">{{ row.tenant_id != null ? getTenantName(row.tenant_id) : '-' }}</span>
              </template>
            </el-table-column>
          </el-table>

          <div class="pagination-bar">
            <el-pagination
              v-model:current-page="trafficPage"
              v-model:page-size="trafficPageSize"
              :page-sizes="[10, 20, 50, 100]"
              :total="trafficTotal"
              layout="total, sizes, prev, pager, next"
              @current-change="handleTrafficPageChange"
              @size-change="handleTrafficSizeChange"
            />
          </div>
        </div>
      </template>
    </template>
  </div>
</template>

<style scoped>
.forbidden-card {
  padding: 40px 20px;
}

.section-switch,
.category-bar {
  margin-bottom: 12px;
}

.traffic-summary-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 12px;
}

.stat-box {
  margin-bottom: 0;
  padding: 14px 16px;
}

.stat-label {
  font-size: 12px;
  color: var(--mut);
}

.stat-value {
  margin-top: 4px;
  font-size: 20px;
  font-weight: 800;
  color: var(--navy);
}

.stat-value.warn {
  color: var(--amber);
}

.query-txt {
  margin-left: 4px;
  font-family: Consolas, monospace;
  font-size: 11px;
  color: var(--mut);
}

@media (max-width: 960px) {
  .traffic-summary-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.filter-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 14px 18px;
}

.table-card {
  padding: 10px 18px 18px;
}

.mono-id {
  font-family: Consolas, monospace;
  color: var(--mut);
  font-weight: 700;
  white-space: nowrap;
}

.mono-time {
  font-family: Consolas, monospace;
  font-size: 11.5px;
  color: var(--txt-sec);
}

.action-code {
  color: var(--blue);
  font-weight: 700;
  font-family: Consolas, monospace;
  background: var(--blue-soft);
  padding: 2px 6px;
  border-radius: 4px;
}

.action-label-chip {
  display: inline-block;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--navy);
  background: #f1f5f9;
  padding: 2px 8px;
  border-radius: 5px;
  cursor: default;
}

.target-txt {
  font-family: Consolas, monospace;
  font-size: 12px;
  color: var(--mut);
}

.detail-truncated {
  display: inline-block;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--txt-sec);
}

.pagination-bar {
  margin-top: 16px;
  display: flex;
  justify-content: flex-end;
}
</style>
