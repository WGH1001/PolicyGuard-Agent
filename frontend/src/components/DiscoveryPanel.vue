<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index'
import { policyLibraryApi, sourceApi } from '@/api'
import type {
  DiscoveryCandidateItem,
  DiscoveryCandidateListResponse,
  DiscoveryChannelItem,
  DiscoveryRunItem,
  PolicyFacetsResponse,
} from '@/api/types'
import { useAuthStore } from '@/stores/auth'

defineOptions({ name: 'DiscoveryPanel' })

const authStore = useAuthStore()

const loadingChannels = ref(false)
const patrolling = ref(false)
const loadingCandidates = ref(false)
const batchImporting = ref(false)

const channels = ref<DiscoveryChannelItem[]>([])
const runs = ref<DiscoveryRunItem[]>([])
const candData = ref<DiscoveryCandidateListResponse | null>(null)
const facets = ref<PolicyFacetsResponse | null>(null)

const selectedChannelIds = ref<string[]>([])
const regionTab = ref<string>('')
const statusFilter = ref<string>('pending')
const regionFilter = ref<string>('')
const modeFilter = ref<string>('')
const verifyFilter = ref<string>('')
const dupFilter = ref<string>('')
const page = ref(1)
const pageSize = ref(20)

const selectedRows = ref<DiscoveryCandidateItem[]>([])
const previewDialogOpen = ref(false)
const previewCandidate = ref<DiscoveryCandidateItem | null>(null)

const VERIFY_LABELS: Record<string, { label: string; type: 'success' | 'warning' | 'danger' | 'info' }> = {
  verified: { label: '验活通过', type: 'success' },
  anti_bot: { label: '反爬/限流', type: 'warning' },
  fake_ip: { label: 'Fake-IP拦截', type: 'warning' },
  ssrf_blocked: { label: 'SSRF拦截', type: 'danger' },
  unreachable: { label: '源站不可达', type: 'danger' },
  parse_failed: { label: '解析/扫描件拒收', type: 'danger' },
}

const DUP_LABELS: Record<string, { label: string; type: 'success' | 'warning' | 'info' }> = {
  new: { label: '全新政策', type: 'success' },
  duplicate_url: { label: 'URL重复', type: 'info' },
  duplicate_sha256: { label: 'SHA256重复', type: 'warning' },
}

const STATUS_LABELS: Record<string, { label: string; type: 'primary' | 'success' | 'info' | 'danger' }> = {
  pending: { label: '待确认', type: 'primary' },
  imported: { label: '已入库', type: 'success' },
  ignored: { label: '已忽略', type: 'info' },
  rejected: { label: '已拦截', type: 'danger' },
}

const MODE_LABELS: Record<string, string> = {
  channel_patrol: '栏目巡检',
  url_import: 'URL直抓',
  ai_discovery: 'AI发现',
}

const filteredChannels = computed(() => {
  if (!regionTab.value) return channels.value
  return channels.value.filter((c) => c.region_code === regionTab.value)
})

const latestRun = computed(() => runs.value[0] || null)

function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null
  const trimmed = url.trim()
  return /^https?:\/\//i.test(trimmed) ? trimmed : null
}

function extractError(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (detail && typeof detail === 'object') {
    return String((detail as { message?: string }).message || fallback)
  }
  if (typeof detail === 'string' && detail.trim()) return detail
  return fallback
}

async function fetchFacets(): Promise<void> {
  try {
    facets.value = await policyLibraryApi.facets()
  } catch {
    // 忽略字典加载失败
  }
}

async function fetchChannelsAndRuns(): Promise<void> {
  if (!authStore.isAdmin) return
  loadingChannels.value = true
  try {
    const [chRes, runRes] = await Promise.all([
      sourceApi.discoveryChannels(),
      sourceApi.discoveryRuns(10),
    ])
    channels.value = chRes.items || []
    runs.value = runRes.items || []
  } catch (err) {
    ElMessage.error(extractError(err, '加载官方巡检栏目失败'))
  } finally {
    loadingChannels.value = false
  }
}

async function fetchCandidates(resetPage = false): Promise<void> {
  if (!authStore.isAdmin) return
  if (resetPage) page.value = 1
  loadingCandidates.value = true
  try {
    candData.value = await sourceApi.discoveryCandidates({
      status: statusFilter.value || undefined,
      region_code: regionFilter.value || undefined,
      discovery_mode: modeFilter.value || undefined,
      verification_status: verifyFilter.value || undefined,
      dup_status: dupFilter.value || undefined,
      page: page.value,
      page_size: pageSize.value,
    })
  } catch (err) {
    ElMessage.error(extractError(err, '加载候选池失败'))
  } finally {
    loadingCandidates.value = false
  }
}

function toggleChannelSelect(cid: string): void {
  const idx = selectedChannelIds.value.indexOf(cid)
  if (idx >= 0) {
    selectedChannelIds.value.splice(idx, 1)
  } else {
    selectedChannelIds.value.push(cid)
  }
}

async function handleRunPatrol(onlySelected: boolean): Promise<void> {
  if (!authStore.isAdmin || patrolling.value) return
  const targetIds = onlySelected
    ? [...selectedChannelIds.value]
    : filteredChannels.value.filter((c) => c.enabled).map((c) => c.channel_id)
  if (targetIds.length === 0) {
    ElMessage.warning('请先勾选至少一个官方栏目')
    return
  }
  patrolling.value = true
  try {
    const res = await sourceApi.runPatrol({
      channel_ids: targetIds,
      limit_per_channel: 8,
    })
    const r = res.run
    ElMessage.success(
      `巡检完成（${r.run_id}）：新候选 ${r.new_candidates_count} 条，重复 ${r.duplicate_count} 条，告警 ${r.error_count} 条`,
    )
    await fetchChannelsAndRuns()
    await fetchCandidates(true)
  } catch (err) {
    ElMessage.error(extractError(err, '执行官方栏目巡检失败'))
  } finally {
    patrolling.value = false
  }
}

function handleSelectionChange(rows: DiscoveryCandidateItem[]): void {
  selectedRows.value = rows
}

function isSelectable(row: DiscoveryCandidateItem): boolean {
  return row.status === 'pending' && row.verification_status === 'verified' && row.dup_status === 'new'
}

async function handleBatchImport(): Promise<void> {
  const eligible = selectedRows.value.filter(isSelectable)
  if (eligible.length === 0) {
    ElMessage.warning('请先勾选状态为「待确认 + 验活通过 + 全新政策」的候选')
    return
  }
  batchImporting.value = true
  try {
    const res = await sourceApi.batchImportCandidates(
      eligible.map((row) => ({
        candidate_id: row.candidate_id,
        title: row.title,
        source_id: row.source_id,
        region_code: row.region_code || '000000',
        policy_type: row.policy_type || '产业扶持',
        issuer: row.issuer,
        document_no: row.document_no,
        published_at: row.published_at,
        deadline: row.deadline,
      })),
    )
    ElMessage.success(
      `批量入库完成：成功 ${res.imported_count} 条，重复跳过 ${res.duplicate_count} 条，失败 ${res.error_count} 条`,
    )
    await fetchCandidates()
  } catch (err) {
    ElMessage.error(extractError(err, '批量入库失败'))
  } finally {
    batchImporting.value = false
  }
}

async function handleIgnore(row: DiscoveryCandidateItem): Promise<void> {
  try {
    await sourceApi.ignoreCandidate(row.candidate_id, 'ignored')
    ElMessage.success('已忽略该候选并清理临时缓存')
    await fetchCandidates()
  } catch (err) {
    ElMessage.error(extractError(err, '忽略失败'))
  }
}

function openPreview(row: DiscoveryCandidateItem): void {
  previewCandidate.value = row
  previewDialogOpen.value = true
}

onMounted(() => {
  void fetchFacets()
  void fetchChannelsAndRuns()
  void fetchCandidates(true)
})
</script>

<template>
  <div v-if="!authStore.isAdmin" class="disc-forbidden">
    <el-alert type="warning" :closable="false" show-icon title="政策巡检与候选池入库仅系统管理员可操作" />
  </div>

  <div v-else class="discovery-panel">
    <section class="disc-card">
      <div class="card-hd">
        <div>
          <h4>重点地区官方栏目巡检（国家级 / 北京 / 辽宁 / 沈阳 · {{ channels.length }} 个白名单栏目）</h4>
          <p>严格限定 *.gov.cn 域名，trust_env=False 逐跳校验重定向与 Fake-IP，先验活抽正文并查重后再人工勾选入库。</p>
        </div>
        <div class="hd-actions">
          <el-button
            size="small"
            :disabled="selectedChannelIds.length === 0"
            :loading="patrolling"
            @click="handleRunPatrol(true)"
          >
            巡检选中栏目 ({{ selectedChannelIds.length }})
          </el-button>
          <el-button
            size="small"
            type="primary"
            :loading="patrolling"
            @click="handleRunPatrol(false)"
          >
            一键巡检当前区域栏目
          </el-button>
        </div>
      </div>

      <div class="region-pills">
        <el-radio-group v-model="regionTab" size="small">
          <el-radio-button value="">全部 ({{ channels.length }})</el-radio-button>
          <el-radio-button value="000000">国家级</el-radio-button>
          <el-radio-button value="110000">北京市</el-radio-button>
          <el-radio-button value="210000">辽宁省</el-radio-button>
          <el-radio-button value="210100">沈阳市</el-radio-button>
        </el-radio-group>
        <el-button size="small" @click="fetchChannelsAndRuns">刷新状态</el-button>
      </div>

      <div v-loading="loadingChannels" class="channel-grid">
        <div
          v-for="ch in filteredChannels"
          :key="ch.channel_id"
          class="channel-item"
          :class="{ selected: selectedChannelIds.includes(ch.channel_id) }"
          @click="toggleChannelSelect(ch.channel_id)"
        >
          <div class="ch-top">
            <span class="ch-name">{{ ch.source_name }}</span>
            <el-tag size="small" effect="plain">{{ ch.region_name }}</el-tag>
          </div>
          <div class="ch-meta">
            <span>{{ ch.default_policy_type }}</span>
            <span v-if="ch.last_check_status" class="ch-status">上次：{{ ch.last_check_status }}</span>
            <a
              v-if="safeExternalUrl(ch.list_url)"
              :href="safeExternalUrl(ch.list_url)!"
              target="_blank"
              rel="noopener noreferrer"
              class="ext-link"
              @click.stop
            >
              栏目入口 ↗
            </a>
          </div>
        </div>
      </div>

      <div v-if="latestRun" class="run-banner">
        <span>
          最近批次：<strong>{{ latestRun.run_id }}</strong>（{{ latestRun.status }}）
          · 抓取 {{ latestRun.fetched_count }} 篇 · 新候选 <strong>{{ latestRun.new_candidates_count }}</strong> 条
          · 重复 {{ latestRun.duplicate_count }} 条 · 告警 {{ latestRun.error_count }} 条
        </span>
        <span v-if="latestRun.alerts.length > 0" class="alert-hint">
          首条告警：{{ latestRun.alerts[0]?.error || latestRun.alerts[0]?.status }}
        </span>
      </div>
    </section>

    <section class="disc-card">
      <div class="card-hd">
        <div>
          <h4>待确认政策候选池（共 {{ candData?.total ?? 0 }} 条）</h4>
          <p>支持微调地区与政策类型后勾选批量入库；入库或忽略后立即清理临时缓存。</p>
        </div>
        <div class="hd-actions">
          <el-button
            size="small"
            type="primary"
            :disabled="selectedRows.length === 0"
            :loading="batchImporting"
            @click="handleBatchImport"
          >
            勾选批量入库 ({{ selectedRows.length }})
          </el-button>
        </div>
      </div>

      <div class="cand-filters">
        <el-select v-model="statusFilter" size="small" clearable placeholder="处理状态" style="width: 120px" @change="fetchCandidates(true)">
          <el-option label="待确认" value="pending" />
          <el-option label="已入库" value="imported" />
          <el-option label="已忽略" value="ignored" />
          <el-option label="已拦截" value="rejected" />
        </el-select>
        <el-select v-model="regionFilter" size="small" clearable placeholder="全部地区" style="width: 120px" @change="fetchCandidates(true)">
          <el-option label="全国" value="000000" />
          <el-option label="北京市" value="110000" />
          <el-option label="辽宁省" value="210000" />
          <el-option label="沈阳市" value="210100" />
        </el-select>
        <el-select v-model="modeFilter" size="small" clearable placeholder="来源模式" style="width: 120px" @change="fetchCandidates(true)">
          <el-option label="栏目巡检" value="channel_patrol" />
          <el-option label="URL直抓" value="url_import" />
        </el-select>
        <el-select v-model="verifyFilter" size="small" clearable placeholder="验活状态" style="width: 130px" @change="fetchCandidates(true)">
          <el-option label="验活通过" value="verified" />
          <el-option label="反爬/限流" value="anti_bot" />
          <el-option label="解析/扫描件拒收" value="parse_failed" />
          <el-option label="Fake-IP拦截" value="fake_ip" />
          <el-option label="SSRF拦截" value="ssrf_blocked" />
        </el-select>
        <el-select v-model="dupFilter" size="small" clearable placeholder="查重状态" style="width: 120px" @change="fetchCandidates(true)">
          <el-option label="全新政策" value="new" />
          <el-option label="URL重复" value="duplicate_url" />
          <el-option label="SHA256重复" value="duplicate_sha256" />
        </el-select>
        <el-button size="small" @click="fetchCandidates()">刷新</el-button>
      </div>

      <el-table
        v-loading="loadingCandidates"
        :data="candData?.items || []"
        size="small"
        border
        stripe
        @selection-change="handleSelectionChange"
      >
        <el-table-column type="selection" width="42" :selectable="isSelectable" />
        <el-table-column label="政策标题 / 链接" min-width="240">
          <template #default="{ row }">
            <div class="cand-title-cell">
              <span class="cand-title">{{ row.title || '未提取标题' }}</span>
              <div class="cand-sub">
                <span v-if="row.document_no">{{ row.document_no }} · </span>
                <span>{{ MODE_LABELS[row.discovery_mode] || row.discovery_mode }}</span>
                <span v-if="row.raw_ext"> · {{ row.raw_ext }}</span>
                <a
                  v-if="safeExternalUrl(row.final_url || row.source_url)"
                  :href="safeExternalUrl(row.final_url || row.source_url)!"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="ext-link"
                >
                  官方原文 ↗
                </a>
              </div>
              <div v-if="row.verification_error" class="err-txt">{{ row.verification_error }}</div>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="地区（可微调）" width="125">
          <template #default="{ row }">
            <el-select v-if="isSelectable(row)" v-model="row.region_code" size="small">
              <el-option v-for="r in facets?.regions || []" :key="r.code" :label="r.name" :value="r.code" />
            </el-select>
            <span v-else>{{ row.region_name || row.region_code || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="政策类型（可微调）" width="130">
          <template #default="{ row }">
            <el-select v-if="isSelectable(row)" v-model="row.policy_type" size="small">
              <el-option v-for="pt in facets?.allowed_policy_types || []" :key="pt" :label="pt" :value="pt" />
            </el-select>
            <span v-else>{{ row.policy_type || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="验活 / 查重" width="160">
          <template #default="{ row }">
            <div class="tag-stack">
              <el-tag size="small" :type="VERIFY_LABELS[row.verification_status]?.type || 'info'" effect="plain">
                {{ VERIFY_LABELS[row.verification_status]?.label || row.verification_status }}
              </el-tag>
              <el-tag size="small" :type="DUP_LABELS[row.dup_status]?.type || 'info'" effect="light">
                {{ DUP_LABELS[row.dup_status]?.label || row.dup_status }}
              </el-tag>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="STATUS_LABELS[row.status]?.type || 'info'">
              {{ STATUS_LABELS[row.status]?.label || row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="130" fixed="right">
          <template #default="{ row }">
            <div class="ops-row">
              <el-button size="small" link type="primary" @click="openPreview(row)">摘要</el-button>
              <el-button
                v-if="row.status === 'pending'"
                size="small"
                link
                type="warning"
                @click="handleIgnore(row)"
              >
                忽略
              </el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>

      <div v-if="(candData?.total ?? 0) > pageSize" class="pager-wrap">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :total="candData?.total || 0"
          layout="total, prev, pager, next"
          background
          @current-change="fetchCandidates()"
        />
      </div>
    </section>

    <el-dialog v-model="previewDialogOpen" title="候选政策正文摘要预览" width="600px" destroy-on-close>
      <template v-if="previewCandidate">
        <div class="preview-meta">
          <div><strong>标题：</strong>{{ previewCandidate.title }}</div>
          <div><strong>文号：</strong>{{ previewCandidate.document_no || '未提取' }}</div>
          <div><strong>发布/截止：</strong>{{ previewCandidate.published_at || '—' }} / {{ previewCandidate.deadline || '—' }}</div>
        </div>
        <div class="preview-box">{{ previewCandidate.extracted_preview || '无正文摘要' }}</div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.discovery-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.disc-card {
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 14px 16px;
  background: var(--card);
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.card-hd {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
}

.card-hd h4 {
  margin: 0;
  font-size: 14px;
  font-weight: 800;
  color: var(--navy);
}

.card-hd p {
  margin: 3px 0 0;
  font-size: 12px;
  color: var(--mut);
}

.hd-actions,
.region-pills,
.cand-filters {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}

.channel-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}

.channel-item {
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 8px 10px;
  background: var(--header-pill-bg);
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.channel-item.selected {
  border-color: var(--blue);
  background: var(--blue-soft);
}

.ch-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
}

.ch-name {
  font-size: 12.5px;
  font-weight: 700;
  color: var(--navy);
}

.ch-meta {
  margin-top: 5px;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 11.5px;
  color: var(--mut);
  flex-wrap: wrap;
}

.run-banner {
  padding: 8px 12px;
  border-radius: 8px;
  background: var(--blue-soft);
  border: 1px solid var(--line);
  font-size: 12px;
  color: var(--txt-sec);
  display: flex;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.alert-hint {
  color: var(--orange);
  font-weight: 600;
}

.cand-title-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.cand-title {
  font-weight: 700;
  color: var(--navy);
}

.cand-sub {
  font-size: 11.5px;
  color: var(--mut);
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.ext-link {
  color: var(--blue);
  text-decoration: none;
}

.ext-link:hover {
  text-decoration: underline;
}

.err-txt {
  font-size: 11.5px;
  color: var(--red);
}

.tag-stack {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.ops-row {
  display: flex;
  gap: 6px;
}

.pager-wrap {
  display: flex;
  justify-content: flex-end;
}

.preview-meta {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12.5px;
  color: var(--txt-sec);
  margin-bottom: 10px;
}

.preview-box {
  background: var(--header-pill-bg);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 12.5px;
  line-height: 1.6;
  max-height: 300px;
  overflow-y: auto;
  white-space: pre-wrap;
}

@media (max-width: 1100px) {
  .channel-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 768px) {
  .channel-grid {
    grid-template-columns: 1fr;
  }
}
</style>
