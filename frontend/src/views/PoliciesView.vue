<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { ElMessageBox } from 'element-plus/es/components/message-box/index'
import { policyLibraryApi, watchlistApi } from '@/api'
import type {
  PolicyFacetsResponse,
  PolicyListItem,
  PolicyListResponse,
  PolicyVersionsResponse,
} from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import { cleanPolicyTitle } from '@/utils/policyTitle'
import ClauseDiffDrawer from '@/components/ClauseDiffDrawer.vue'

const router = useRouter()
const authStore = useAuthStore()

const loading = ref(false)
const listData = ref<PolicyListResponse | null>(null)
const facets = ref<PolicyFacetsResponse | null>(null)

const page = ref(1)
const pageSize = ref(20)
const keyword = ref('')
const regionCode = ref('')
const industryCode = ref('')
const policyType = ref('')
const statusFilter = ref('')
const contentStatus = ref('')
const sourceId = ref('')
const sortBy = ref<'published_desc' | 'deadline_asc' | 'updated_desc'>('published_desc')

const claimingId = ref<string | null>(null)
const backfillingId = ref<string | null>(null)
const batchBackfilling = ref(false)
const checkingUpdateId = ref<string | null>(null)
const batchCheckingUpdates = ref(false)

// 仅外链原地上传/粘贴补齐弹窗（仅 admin）
const backfillDialogOpen = ref(false)
const backfillSubmitting = ref(false)
const backfillTarget = ref<PolicyListItem | null>(null)
const backfillMode = ref<'file' | 'text'>('file')
const backfillFile = ref<File | null>(null)
const backfillFileInputRef = ref<HTMLInputElement | null>(null)
const backfillRawText = ref('')
const backfillSourceUrl = ref('')

// 版本 / 附件抽屉
const versionDrawerOpen = ref(false)
const loadingVersions = ref(false)
const versionsData = ref<PolicyVersionsResponse | null>(null)

// 条款对比抽屉
const diffOpen = ref(false)
const diffPolicyId = ref('')
const diffCompareTo = ref<string | null>(null)
const diffPolicyTitle = ref('')

// 手动导入弹窗（仅 admin）
const importOpen = ref(false)
const importing = ref(false)
const importMode = ref<'file' | 'text' | 'url'>('file')
const importFile = ref<File | null>(null)
const fileInputRef = ref<HTMLInputElement | null>(null)
const fetchUrlInput = ref('')
const fetchingUrl = ref(false)
const fetchedCandidateId = ref<string | null>(null)
const fetchStatusHint = ref('')
const fetchPreviewText = ref('')
const fetchOk = ref(false)
const impTitle = ref('')
const impSourceId = ref('')
const impRegionCode = ref('110000')
const impPolicyType = ref('财政补贴')
const impIndustries = ref<string[]>([])
const impIssuer = ref('')
const impDocumentNo = ref('')
const impPublishedAt = ref<string | null>(null)
const impDeadline = ref<string | null>(null)
const impSourceUrl = ref('')
const impRawText = ref('')
const impStatus = ref('active')

// 状态/版本维护弹窗（仅 admin）
const statusDialogOpen = ref(false)
const savingStatus = ref(false)
const statusTarget = ref<PolicyListItem | null>(null)
const editStatus = ref('active')
const editRevisionOf = ref<string | null>(null)
const editSupersedes = ref<string | null>(null)
const editEffectiveTo = ref<string | null>(null)
const editDeadline = ref<string | null>(null)
const linkCandidates = ref<PolicyListItem[]>([])

const STATUS_LABELS: Record<string, string> = {
  active: '现行有效',
  closed: '已关闭',
  expired: '已过期',
  superseded: '已被替代',
  revoked: '已废止',
}

const RELATION_LABELS: Record<string, string> = {
  revision_of: '修订自',
  supersedes: '替代',
  revised_by: '被修订为',
  superseded_by: '被替代为',
}

const activeSources = computed(() =>
  (facets.value?.sources || []).filter((s) => s.status !== 'disabled'),
)

function statusTagType(status: string): 'success' | 'danger' | 'warning' | 'info' {
  if (status === 'active') return 'success'
  if (status === 'superseded' || status === 'revoked') return 'danger'
  if (status === 'expired') return 'warning'
  return 'info'
}

function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null
  const trimmed = url.trim()
  return /^https?:\/\//i.test(trimmed) ? trimmed : null
}

function formatBytes(size: number | null): string {
  if (!size) return '—'
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / (1024 * 1024)).toFixed(2)} MB`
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
    // 筛选字典失败不阻断列表读取
  }
}

async function fetchList(resetPage = false): Promise<void> {
  if (resetPage) page.value = 1
  loading.value = true
  try {
    listData.value = await policyLibraryApi.list({
      page: page.value,
      page_size: pageSize.value,
      keyword: keyword.value.trim() || undefined,
      region_code: regionCode.value || undefined,
      industry_code: industryCode.value || undefined,
      policy_type: policyType.value || undefined,
      status: statusFilter.value || undefined,
      content_status: contentStatus.value || undefined,
      source_id: sourceId.value || undefined,
      sort: sortBy.value,
    })
  } catch (err) {
    ElMessage.error(extractError(err, '加载政策库失败'))
  } finally {
    loading.value = false
  }
}

function clickPill(mode: 'all' | 'full_text' | 'link_only' | 'active'): void {
  if (mode === 'all') {
    contentStatus.value = ''
    statusFilter.value = ''
  } else if (mode === 'full_text' || mode === 'link_only') {
    contentStatus.value = contentStatus.value === mode ? '' : mode
    statusFilter.value = ''
  } else {
    statusFilter.value = statusFilter.value === 'active' ? '' : 'active'
    contentStatus.value = ''
  }
  void fetchList(true)
}

function resetFilters(): void {
  keyword.value = ''
  regionCode.value = ''
  industryCode.value = ''
  policyType.value = ''
  statusFilter.value = ''
  contentStatus.value = ''
  sourceId.value = ''
  sortBy.value = 'published_desc'
  void fetchList(true)
}

async function openVersions(item: PolicyListItem): Promise<void> {
  versionDrawerOpen.value = true
  loadingVersions.value = true
  versionsData.value = null
  try {
    versionsData.value = await policyLibraryApi.versions(item.policy_id)
  } catch (err) {
    ElMessage.error(extractError(err, '加载版本与附件信息失败'))
  } finally {
    loadingVersions.value = false
  }
}

function openDiff(basePolicyId: string, compareTo: string, title: string): void {
  diffPolicyId.value = basePolicyId
  diffCompareTo.value = compareTo
  diffPolicyTitle.value = title
  diffOpen.value = true
}

async function handleClaim(item: PolicyListItem): Promise<void> {
  claimingId.value = item.policy_id
  try {
    const res = await watchlistApi.claim({ policy_id: item.policy_id })
    if (res.is_expired) {
      ElMessage.warning('该政策非现行状态，已以「已失效」加入关注台账')
    } else {
      ElMessage.success('已加入关注台账并同步申报日历节点')
    }
  } catch (err) {
    ElMessage.warning(extractError(err, '加入台账失败'))
  } finally {
    claimingId.value = null
  }
}

function openImport(): void {
  importMode.value = 'file'
  importFile.value = null
  if (fileInputRef.value) fileInputRef.value.value = ''
  impTitle.value = ''
  impSourceId.value = activeSources.value[0]?.source_id || ''
  impRegionCode.value = '110000'
  impPolicyType.value = facets.value?.allowed_policy_types[0] || '财政补贴'
  impIndustries.value = []
  impIssuer.value = ''
  impDocumentNo.value = ''
  impPublishedAt.value = null
  impDeadline.value = null
  impSourceUrl.value = ''
  impRawText.value = ''
  impStatus.value = 'active'
  fetchUrlInput.value = ''
  fetchedCandidateId.value = null
  fetchStatusHint.value = ''
  fetchPreviewText.value = ''
  fetchOk.value = false
  importOpen.value = true
}

async function handleFetchUrlPreview(): Promise<void> {
  const u = fetchUrlInput.value.trim()
  if (!u) {
    ElMessage.warning('请先输入官方/科研政策 URL（.gov.cn / .edu.cn / .org.cn / .ac.cn）')
    return
  }
  fetchingUrl.value = true
  fetchedCandidateId.value = null
  fetchStatusHint.value = ''
  fetchPreviewText.value = ''
  fetchOk.value = false
  try {
    const res = await policyLibraryApi.fetchUrl({
      url: u,
      source_id: impSourceId.value || null,
      region_code: impRegionCode.value || null,
      policy_type: impPolicyType.value || null,
    })
    if (!res.ok) {
      fetchStatusHint.value = res.verification_error || `抓取失败：${res.verification_status}`
      ElMessage.warning(fetchStatusHint.value)
      return
    }
    if (res.dup_status !== 'new') {
      fetchStatusHint.value = '该网址或正文与政策库已有记录重复，禁止重复入库'
      ElMessage.warning(fetchStatusHint.value)
      return
    }
    const c = res.candidate
    fetchedCandidateId.value = res.candidate_id
    fetchOk.value = true
    fetchStatusHint.value = `验活并抽取成功（${c.raw_ext || '.html'}），请核对元数据后点击确认导入`
    if (c.title) impTitle.value = c.title
    if (c.source_id) impSourceId.value = c.source_id
    if (c.region_code) impRegionCode.value = c.region_code
    if (c.policy_type) impPolicyType.value = c.policy_type
    if (c.issuer) impIssuer.value = c.issuer
    if (c.document_no) impDocumentNo.value = c.document_no
    if (c.published_at) impPublishedAt.value = c.published_at
    if (c.deadline) impDeadline.value = c.deadline
    impSourceUrl.value = c.final_url || c.source_url || u
    fetchPreviewText.value = c.extracted_preview || ''
    ElMessage.success('官方 URL 抓取预览成功')
  } catch (err) {
    fetchStatusHint.value = extractError(err, '官方 URL 抓取失败')
    ElMessage.error(fetchStatusHint.value)
  } finally {
    fetchingUrl.value = false
  }
}

function handleFileChange(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const f = input.files?.[0] || null
  if (!f) {
    importFile.value = null
    return
  }
  const lower = f.name.toLowerCase()
  if (!/\.(html|htm|txt|md|docx|pdf)$/.test(lower)) {
    ElMessage.error('仅支持 .html / .htm / .txt / .md / .docx / .pdf 格式文件')
    input.value = ''
    importFile.value = null
    return
  }
  importFile.value = f
}

async function submitImport(): Promise<void> {
  if (importMode.value === 'url') {
    if (!fetchedCandidateId.value || !fetchOk.value) {
      ElMessage.warning('请先点击「抓取预览」并确保验活通过且非重复')
      return
    }
    if (!impTitle.value.trim() || !impRegionCode.value || !impPolicyType.value) {
      ElMessage.warning('请填写政策标题、地区与政策类型')
      return
    }
    importing.value = true
    try {
      const res = await policyLibraryApi.importUrl({
        candidate_id: fetchedCandidateId.value,
        title: impTitle.value.trim(),
        source_id: impSourceId.value || null,
        region_code: impRegionCode.value,
        policy_type: impPolicyType.value,
        industry_codes: impIndustries.value,
        issuer: impIssuer.value.trim() || null,
        document_no: impDocumentNo.value.trim() || null,
        published_at: impPublishedAt.value || null,
        deadline: impDeadline.value || null,
        status: impStatus.value,
      })
      importOpen.value = false
      ElMessage.success(`URL 抓取入库成功，已切分 ${res.clause_count} 段原文条款`)
      await fetchFacets()
      await fetchList(true)
    } catch (err) {
      ElMessage.error(extractError(err, 'URL 抓取入库失败'))
    } finally {
      importing.value = false
    }
    return
  }

  if (!impTitle.value.trim() || !impSourceId.value || !impRegionCode.value || !impPolicyType.value) {
    ElMessage.warning('请填写政策标题、官方来源、地区与政策类型')
    return
  }
  importing.value = true
  try {
    let res
    if (importMode.value === 'file') {
      if (!importFile.value) {
        ElMessage.warning('请选择待导入的官方文件')
        importing.value = false
        return
      }
      const fd = new FormData()
      fd.append('file', importFile.value)
      fd.append('title', impTitle.value.trim())
      fd.append('source_id', impSourceId.value)
      fd.append('region_code', impRegionCode.value)
      fd.append('policy_type', impPolicyType.value)
      fd.append('status', impStatus.value)
      for (const ind of impIndustries.value) fd.append('industry_codes', ind)
      if (impIssuer.value.trim()) fd.append('issuer', impIssuer.value.trim())
      if (impDocumentNo.value.trim()) fd.append('document_no', impDocumentNo.value.trim())
      if (impPublishedAt.value) fd.append('published_at', impPublishedAt.value)
      if (impDeadline.value) fd.append('deadline', impDeadline.value)
      if (impSourceUrl.value.trim()) fd.append('source_url', impSourceUrl.value.trim())
      res = await policyLibraryApi.importFile(fd)
    } else {
      if (!impRawText.value.trim()) {
        ElMessage.warning('请粘贴官方政策正文文本')
        importing.value = false
        return
      }
      res = await policyLibraryApi.importText({
        title: impTitle.value.trim(),
        source_id: impSourceId.value,
        region_code: impRegionCode.value,
        policy_type: impPolicyType.value,
        raw_text: impRawText.value,
        industry_codes: impIndustries.value,
        issuer: impIssuer.value.trim() || null,
        document_no: impDocumentNo.value.trim() || null,
        published_at: impPublishedAt.value || null,
        deadline: impDeadline.value || null,
        status: impStatus.value,
        source_url: impSourceUrl.value.trim() || null,
      })
    }
    importOpen.value = false
    ElMessage.success(`导入成功，已切分 ${res.clause_count} 段原文条款`)
    await fetchFacets()
    await fetchList(true)
  } catch (err) {
    ElMessage.error(extractError(err, '手动导入失败'))
  } finally {
    importing.value = false
  }
}

async function openStatusDialog(item: PolicyListItem): Promise<void> {
  statusTarget.value = item
  editStatus.value = item.status
  editRevisionOf.value = item.revision_of
  editSupersedes.value = item.supersedes
  editEffectiveTo.value = item.effective_to
  editDeadline.value = item.deadline
  statusDialogOpen.value = true
  try {
    const res = await policyLibraryApi.list({ page: 1, page_size: 100 })
    linkCandidates.value = (res.items || []).filter((p) => p.policy_id !== item.policy_id)
  } catch {
    linkCandidates.value = []
  }
}

async function saveStatus(): Promise<void> {
  if (!statusTarget.value) return
  savingStatus.value = true
  try {
    await policyLibraryApi.updateStatus(statusTarget.value.policy_id, {
      status: editStatus.value,
      revision_of: editRevisionOf.value || null,
      supersedes: editSupersedes.value || null,
      effective_to: editEffectiveTo.value || null,
      deadline: editDeadline.value || null,
    })
    statusDialogOpen.value = false
    ElMessage.success('政策状态与版本链已更新（原文正文未修改）')
    await fetchList()
  } catch (err) {
    ElMessage.error(extractError(err, '更新状态失败'))
  } finally {
    savingStatus.value = false
  }
}

function openBackfillDialog(item: PolicyListItem): void {
  backfillTarget.value = item
  backfillMode.value = 'file'
  backfillFile.value = null
  if (backfillFileInputRef.value) backfillFileInputRef.value.value = ''
  backfillRawText.value = ''
  backfillSourceUrl.value = item.source_url || ''
  backfillDialogOpen.value = true
}

function handleBackfillFileChange(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const f = input.files?.[0] || null
  if (!f) {
    backfillFile.value = null
    return
  }
  if (!/\.(html|htm|txt|md|docx|pdf)$/i.test(f.name)) {
    ElMessage.error('仅支持 .html / .htm / .txt / .md / .docx / .pdf 格式文件')
    input.value = ''
    backfillFile.value = null
    return
  }
  backfillFile.value = f
}

async function handleBackfillUrl(item: PolicyListItem): Promise<void> {
  if (backfillingId.value) return
  backfillingId.value = item.policy_id
  try {
    const res = await policyLibraryApi.backfillUrl(item.policy_id)
    if (res.ok) {
      ElMessage.success(res.message || `补齐成功，已切分 ${res.clause_count} 段原文条款`)
      await Promise.all([fetchFacets(), fetchList()])
    } else {
      try {
        await ElMessageBox.confirm(
          `${res.message || '官方页面暂时无法直抓正文'}。是否立即通过上传文件或粘贴正文原地补齐？`,
          '一键抓正文未成功',
          {
            confirmButtonText: '上传 / 粘贴补齐',
            cancelButtonText: '暂不处理',
            type: 'warning',
          },
        )
        openBackfillDialog(item)
      } catch {
        // 用户取消
      }
    }
  } catch (err) {
    ElMessage.error(extractError(err, '一键抓正文失败'))
  } finally {
    backfillingId.value = null
  }
}

async function submitBackfill(): Promise<void> {
  if (!backfillTarget.value) return
  backfillSubmitting.value = true
  try {
    let res
    if (backfillMode.value === 'file') {
      if (!backfillFile.value) {
        ElMessage.warning('请选择待补齐的政策原文文件')
        backfillSubmitting.value = false
        return
      }
      const fd = new FormData()
      fd.append('file', backfillFile.value)
      if (backfillSourceUrl.value.trim()) {
        fd.append('source_url', backfillSourceUrl.value.trim())
      }
      res = await policyLibraryApi.backfillFile(backfillTarget.value.policy_id, fd)
    } else {
      if (!backfillRawText.value.trim()) {
        ElMessage.warning('请粘贴官方政策正文文本（至少 20 字）')
        backfillSubmitting.value = false
        return
      }
      res = await policyLibraryApi.backfillText(backfillTarget.value.policy_id, {
        raw_text: backfillRawText.value,
        source_url: backfillSourceUrl.value.trim() || null,
      })
    }
    backfillDialogOpen.value = false
    ElMessage.success(`原地补齐成功，已切分 ${res.clause_count} 段原文条款`)
    await Promise.all([fetchFacets(), fetchList()])
  } catch (err) {
    ElMessage.error(extractError(err, '原地补齐正文失败'))
  } finally {
    backfillSubmitting.value = false
  }
}

async function handleBatchBackfillLinkOnly(): Promise<void> {
  if (batchBackfilling.value) return
  batchBackfilling.value = true
  try {
    const res = await policyLibraryApi.backfillBatch({ limit: 50 })
    if (res.total === 0) {
      ElMessage.info('当前库内暂无带官方链接的仅外链政策可补抓')
    } else if (res.succeeded > 0) {
      ElMessage.success(`批量补抓完成：共处理 ${res.total} 篇，成功补齐 ${res.succeeded} 篇，未成功 ${res.failed} 篇`)
    } else {
      ElMessage.warning(`批量补抓完成：共处理 ${res.total} 篇，均未成功（可能受反爬或链接失效影响），可对单篇点击「上传补齐」`)
    }
    await Promise.all([fetchFacets(), fetchList()])
  } catch (err) {
    ElMessage.error(extractError(err, '批量补抓仅外链失败'))
  } finally {
    batchBackfilling.value = false
  }
}

async function handleCheckSingleUpdate(item: PolicyListItem): Promise<void> {
  if (checkingUpdateId.value) return
  checkingUpdateId.value = item.policy_id
  try {
    const res = await policyLibraryApi.checkUpdate(item.policy_id)
    if (res.status === 'unchanged') {
      ElMessage.success(res.message || '官网正文核验一致，暂无更新')
    } else if (res.status === 'updated' && res.new_policy_id) {
      const ds = res.diff_summary
      const summaryTxt = ds ? `（修改 ${ds.modified} 条、新增 ${ds.added} 条、删除 ${ds.removed} 条）` : ''
      ElMessage.success(`检测到官网更新并已新建修订版${summaryTxt}`)
      await Promise.all([fetchFacets(), fetchList()])
      openDiff(res.new_policy_id, item.policy_id, cleanPolicyTitle(item.title))
    } else if (res.status === 'already_recorded') {
      ElMessage.info(res.message)
    } else {
      ElMessage.warning(res.message || '暂无法完成官网更新检测')
    }
  } catch (err) {
    ElMessage.error(extractError(err, '检测官网更新失败'))
  } finally {
    checkingUpdateId.value = null
  }
}

async function handleBatchCheckUpdates(): Promise<void> {
  if (batchCheckingUpdates.value) return
  batchCheckingUpdates.value = true
  try {
    const res = await policyLibraryApi.checkUpdatesBatch({ limit: 30 })
    if (res.checked === 0) {
      ElMessage.info('当前库内暂无可巡检的现行含正文官方政策')
    } else {
      const msg = `官网更新巡检完成：共核验 ${res.checked} 篇，发现更新 ${res.updated} 篇，核验一致 ${res.unchanged} 篇，抓取失败 ${res.failed} 篇`
      if (res.updated > 0) {
        ElMessage.success(msg)
      } else {
        ElMessage.info(msg)
      }
      await Promise.all([fetchFacets(), fetchList()])
    }
  } catch (err) {
    ElMessage.error(extractError(err, '批量检测官网更新失败'))
  } finally {
    batchCheckingUpdates.value = false
  }
}

function handleBatchGovernanceCommand(command: string): void {
  if (command === 'backfill-link-only') {
    void handleBatchBackfillLinkOnly()
  } else if (command === 'check-updates') {
    void handleBatchCheckUpdates()
  }
}

onMounted(() => {
  void fetchFacets()
  void fetchList()
})
</script>

<template>
  <div class="policies-page">
    <div class="page-head">
      <div>
        <h2>政策库与来源治理</h2>
        <p>全局共享政策目录：支持多维组合检索、版本与附件溯源；仅外链政策显式标注，管理员可手动保底导入并维护状态。</p>
      </div>
      <div class="head-actions">
        <el-dropdown
          v-if="authStore.isAdmin"
          trigger="click"
          :disabled="batchBackfilling || batchCheckingUpdates"
          @command="handleBatchGovernanceCommand"
        >
          <el-button plain :loading="batchBackfilling || batchCheckingUpdates">
            批量治理 ▾
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item
                command="backfill-link-only"
                :disabled="(listData?.counts.link_only_count ?? 0) === 0"
              >
                批量补抓仅外链
              </el-dropdown-item>
              <el-dropdown-item command="check-updates">
                批量检测官网更新
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button v-if="authStore.isAdmin" @click="router.push('/admin/discovery')">
          政策发现与来源治理
        </el-button>
        <el-button v-if="authStore.isAdmin" type="primary" @click="openImport">
          手动导入政策
        </el-button>
      </div>
    </div>

    <div v-if="listData" class="pills-grid">
      <button
        type="button"
        class="pill-card"
        :class="{ active: !contentStatus && !statusFilter }"
        @click="clickPill('all')"
      >
        <span class="pill-label">全部政策</span>
        <span class="pill-num">{{ listData.counts.total_all }}</span>
      </button>
      <button
        type="button"
        class="pill-card ok"
        :class="{ active: contentStatus === 'full_text' }"
        @click="clickPill('full_text')"
      >
        <span class="pill-label">含原文正文</span>
        <span class="pill-num">{{ listData.counts.full_text_count }}</span>
      </button>
      <button
        type="button"
        class="pill-card warn"
        :class="{ active: contentStatus === 'link_only' }"
        @click="clickPill('link_only')"
      >
        <span class="pill-label">正文待补充（仅外链）</span>
        <span class="pill-num">{{ listData.counts.link_only_count }}</span>
      </button>
      <button
        type="button"
        class="pill-card ok"
        :class="{ active: statusFilter === 'active' }"
        @click="clickPill('active')"
      >
        <span class="pill-label">现行有效</span>
        <span class="pill-num">{{ listData.counts.active_count }}</span>
      </button>
    </div>

    <el-card shadow="never" class="filter-card">
      <div class="filter-grid">
        <el-input
          v-model="keyword"
          size="small"
          clearable
          placeholder="搜标题 / 文号 / 发文机关"
          @keyup.enter="fetchList(true)"
          @clear="fetchList(true)"
        />
        <el-select v-model="regionCode" size="small" clearable placeholder="全部地区" @change="fetchList(true)">
          <el-option v-for="r in facets?.regions || []" :key="r.code" :label="r.name" :value="r.code" />
        </el-select>
        <el-select v-model="industryCode" size="small" clearable placeholder="全部行业" @change="fetchList(true)">
          <el-option v-for="i in facets?.industries || []" :key="i.code" :label="i.name" :value="i.code" />
        </el-select>
        <el-select v-model="policyType" size="small" clearable placeholder="全部类型" @change="fetchList(true)">
          <el-option
            v-for="t in facets?.policy_types || []"
            :key="t.value"
            :label="`${t.value} (${t.count})`"
            :value="t.value"
          />
        </el-select>
        <el-select v-model="statusFilter" size="small" clearable placeholder="全部状态" @change="fetchList(true)">
          <el-option
            v-for="s in facets?.statuses || []"
            :key="s.value"
            :label="`${STATUS_LABELS[s.value] || s.value} (${s.count})`"
            :value="s.value"
          />
        </el-select>
        <el-select v-model="contentStatus" size="small" clearable placeholder="正文状态" @change="fetchList(true)">
          <el-option label="含原文正文" value="full_text" />
          <el-option label="正文待补充（仅外链）" value="link_only" />
        </el-select>
        <el-select v-model="sourceId" size="small" clearable filterable placeholder="全部来源" @change="fetchList(true)">
          <el-option
            v-for="s in facets?.sources || []"
            :key="s.source_id"
            :label="`${s.source_name} (${s.policy_count})`"
            :value="s.source_id"
          />
        </el-select>
        <el-select v-model="sortBy" size="small" @change="fetchList(true)">
          <el-option label="发布时间降序" value="published_desc" />
          <el-option label="截止日期升序" value="deadline_asc" />
          <el-option label="最近更新降序" value="updated_desc" />
        </el-select>
      </div>
      <div class="filter-actions">
        <span class="match-total">共筛选出 <strong>{{ listData?.total ?? 0 }}</strong> 篇政策</span>
        <div>
          <el-button size="small" @click="resetFilters">重置</el-button>
          <el-button size="small" type="primary" :loading="loading" @click="fetchList(true)">筛选</el-button>
        </div>
      </div>
    </el-card>

    <div v-loading="loading" class="list-wrap">
      <el-empty v-if="!loading && listData && listData.items.length === 0" description="暂无符合筛选条件的政策" />

      <el-card
        v-for="item in listData?.items || []"
        :key="item.policy_id"
        shadow="never"
        class="policy-card"
        :class="{ 'is-link-only': item.content_status === 'link_only' }"
      >
        <div class="card-top">
          <div class="card-main">
            <div class="title-line">
              <router-link
                v-if="item.content_status !== 'link_only'"
                :to="`/policies/${encodeURIComponent(item.policy_id)}`"
                class="policy-title"
              >
                {{ cleanPolicyTitle(item.title) }}
              </router-link>
              <span v-else class="policy-title is-static">{{ cleanPolicyTitle(item.title) }}</span>

              <el-tag :type="statusTagType(item.status)" size="small" effect="dark">
                {{ STATUS_LABELS[item.status] || item.status }}
              </el-tag>
              <el-tag v-if="item.content_status === 'link_only'" type="warning" size="small" effect="plain">
                {{ item.body_status_label || '正文待补充（仅外链）' }}
              </el-tag>
              <el-tag v-else type="success" size="small" effect="plain">有原文正文</el-tag>
            </div>

            <div class="meta-line">
              <span v-if="item.issuer">发文机关：{{ item.issuer }}</span>
              <span v-if="item.document_no">文号：{{ item.document_no }}</span>
              <span v-if="item.region_name">地区：{{ item.region_name }}</span>
              <span v-if="item.policy_type">类型：{{ item.policy_type }}</span>
              <span v-if="item.source_name">来源：{{ item.source_name }}</span>
              <span v-if="item.published_at">发布：{{ item.published_at }}</span>
              <span v-if="item.deadline">截止：{{ item.deadline }}</span>
            </div>

            <div v-if="item.industries.length" class="tag-row">
              <el-tag v-for="ind in item.industries" :key="ind.industry_code" size="small" effect="plain" type="info">
                {{ ind.industry_name }}
              </el-tag>
            </div>
          </div>

          <div class="card-actions">
            <template v-if="authStore.isAdmin && item.content_status === 'link_only'">
              <el-button
                v-if="safeExternalUrl(item.source_url)"
                size="small"
                type="warning"
                plain
                :loading="backfillingId === item.policy_id"
                @click="handleBackfillUrl(item)"
              >
                一键抓正文
              </el-button>
              <el-button
                size="small"
                type="primary"
                plain
                @click="openBackfillDialog(item)"
              >
                上传补齐
              </el-button>
            </template>
            <el-button
              v-if="authStore.isAdmin && item.content_status !== 'link_only' && safeExternalUrl(item.source_url)"
              size="small"
              plain
              :loading="checkingUpdateId === item.policy_id"
              @click="handleCheckSingleUpdate(item)"
            >
              检测更新
            </el-button>
            <el-button
              v-if="item.content_status !== 'link_only'"
              size="small"
              type="primary"
              plain
              @click="router.push({ path: '/qa', query: { policy_id: item.policy_id } })"
            >
              提问
            </el-button>
            <el-button size="small" plain @click="openVersions(item)">版本与附件</el-button>
            <el-button
              size="small"
              type="primary"
              plain
              :loading="claimingId === item.policy_id"
              @click="handleClaim(item)"
            >
              加入台账
            </el-button>
            <el-button
              v-if="authStore.isAdmin"
              size="small"
              @click="openStatusDialog(item)"
            >
              维护状态/版本
            </el-button>
          </div>
        </div>

        <div class="card-foot">
          <span v-if="item.content_status === 'link_only'" class="link-only-hint">
            仅收录官方元数据与外链，不生成自动解读或进入引用校验。
          </span>
          <router-link
            v-else
            :to="`/policies/${encodeURIComponent(item.policy_id)}`"
            class="detail-link"
          >
            查看详情与解读 →
          </router-link>

          <a
            v-if="safeExternalUrl(item.source_url)"
            :href="safeExternalUrl(item.source_url)!"
            target="_blank"
            rel="noopener noreferrer"
            class="ext-link"
          >
            打开官方原文 ↗
          </a>
        </div>
      </el-card>
    </div>

    <div v-if="listData && listData.total > 0" class="pager-wrap">
      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :total="listData.total"
        :page-sizes="[10, 20, 50]"
        layout="total, sizes, prev, pager, next"
        background
        @current-change="fetchList()"
        @size-change="fetchList(true)"
      />
    </div>

    <!-- 版本与附件溯源抽屉 -->
    <el-drawer
      v-model="versionDrawerOpen"
      :title="versionsData ? `版本与附件 · ${versionsData.policy.title}` : '版本与附件'"
      size="540px"
    >
      <div v-loading="loadingVersions" class="drawer-body">
        <template v-if="versionsData">
          <div class="drawer-section">
            <h4>官方来源摘要</h4>
            <div v-if="versionsData.source" class="kv-box">
              <div>来源名称：<strong>{{ versionsData.source.source_name }}</strong></div>
              <div>上次检查成功：{{ versionsData.source.last_checked || '未记录' }}</div>
              <a
                v-if="safeExternalUrl(versionsData.source.source_url)"
                :href="safeExternalUrl(versionsData.source.source_url)!"
                target="_blank"
                rel="noopener noreferrer"
                class="ext-link"
              >
                访问官方来源门户 ↗
              </a>
            </div>
            <div v-else class="muted-txt">暂无来源关联记录</div>
          </div>

          <div class="drawer-section">
            <h4>原始文件与附件（{{ versionsData.files.length }}）</h4>
            <el-empty v-if="versionsData.files.length === 0" description="暂无落盘文件（仅外链政策）" />
            <div v-for="(f, idx) in versionsData.files" :key="idx" class="file-card">
              <div class="file-top">
                <el-tag size="small" effect="plain">{{ f.role === 'body' ? '正文文件' : '附件材料' }}</el-tag>
                <el-tag size="small" :type="f.parse_status === 'parsed' ? 'success' : 'warning'" effect="light">
                  {{ f.parse_status === 'parsed' ? '已解析' : f.parse_status || '待处理' }}
                </el-tag>
                <span class="muted-txt">{{ formatBytes(f.byte_size) }}</span>
              </div>
              <div v-if="f.sha256" class="sha-txt">校验摘要：{{ f.sha256.slice(0, 16) }}…</div>
            </div>
          </div>

          <div class="drawer-section">
            <h4>关联版本关系</h4>
            <el-empty v-if="versionsData.related_versions.length === 0" description="库内暂无关联的新旧修订或替代版本" />
            <div v-for="rel in versionsData.related_versions" :key="rel.policy_id" class="rel-card">
              <div class="rel-head">
                <el-tag size="small" type="info" effect="plain">{{ RELATION_LABELS[rel.relation] || rel.relation }}</el-tag>
                <el-tag size="small" :type="statusTagType(rel.status)" effect="light">
                  {{ STATUS_LABELS[rel.status] || rel.status }}
                </el-tag>
              </div>
              <div class="rel-title">{{ rel.title }}</div>
              <el-button
                size="small"
                link
                type="primary"
                @click="openDiff(versionsData.policy.policy_id, rel.policy_id, versionsData.policy.title)"
              >
                对比条款差异 →
              </el-button>
            </div>
          </div>
        </template>
      </div>
    </el-drawer>

    <!-- 手动保底导入弹窗（仅 admin） -->
    <el-dialog v-model="importOpen" title="手动保底导入官方政策" width="600px" destroy-on-close>
      <el-alert
        type="info"
        :closable="false"
        show-icon
        class="dialog-alert"
        title="支持 .html / .htm / .txt / .md / .docx / .pdf（文本型）上传或直接粘贴正文，按字节 SHA256 严格去重。"
      />
      <el-form label-width="100px">
        <el-form-item label="导入方式">
          <el-radio-group v-model="importMode" size="small">
            <el-radio-button value="file">上传文件</el-radio-button>
            <el-radio-button value="text">粘贴正文</el-radio-button>
            <el-radio-button value="url">官方 URL 抓取</el-radio-button>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="importMode === 'file'" label="官方文件" required>
          <input
            ref="fileInputRef"
            type="file"
            accept=".html,.htm,.txt,.md,.docx,.pdf"
            @change="handleFileChange"
          />
          <div v-if="importFile" class="muted-txt" style="margin-left: 8px">
            已选：{{ importFile.name }}（{{ formatBytes(importFile.size) }}）
          </div>
        </el-form-item>

        <el-form-item v-else-if="importMode === 'text'" label="政策正文" required>
          <el-input
            v-model="impRawText"
            type="textarea"
            :rows="5"
            placeholder="粘贴来自官方门户的完整正文（至少 20 字）"
          />
        </el-form-item>

        <template v-else>
          <el-form-item label="官方 URL" required>
            <div style="display: flex; gap: 8px; width: 100%">
              <el-input
                v-model="fetchUrlInput"
                placeholder="输入 .gov.cn / .edu.cn / .org.cn / .ac.cn 政策详情页或文本型 PDF 链接"
                @keyup.enter="handleFetchUrlPreview"
              />
              <el-button type="primary" plain :loading="fetchingUrl" @click="handleFetchUrlPreview">
                抓取预览
              </el-button>
            </div>
          </el-form-item>
          <el-form-item v-if="fetchStatusHint" label="验活状态">
            <el-tag :type="fetchOk ? 'success' : 'warning'" effect="plain">{{ fetchStatusHint }}</el-tag>
          </el-form-item>
          <el-form-item v-if="fetchPreviewText" label="正文摘要">
            <el-input :model-value="fetchPreviewText" type="textarea" :rows="4" readonly />
          </el-form-item>
        </template>

        <el-form-item label="政策标题" required>
          <el-input v-model="impTitle" placeholder="填写官方完整标题" />
        </el-form-item>
        <el-form-item label="官方来源" :required="importMode !== 'url'">
          <el-select v-model="impSourceId" filterable clearable style="width: 100%" placeholder="选择已登记的启用来源（URL 抓取可留空自动按域名建源）">
            <el-option v-for="s in activeSources" :key="s.source_id" :label="s.source_name" :value="s.source_id" />
          </el-select>
        </el-form-item>
        <el-form-item label="地区" required>
          <el-select v-model="impRegionCode" filterable style="width: 100%">
            <el-option v-for="r in facets?.regions || []" :key="r.code" :label="r.name" :value="r.code" />
          </el-select>
        </el-form-item>
        <el-form-item label="政策类型" required>
          <el-select v-model="impPolicyType" style="width: 100%">
            <el-option v-for="pt in facets?.allowed_policy_types || []" :key="pt" :label="pt" :value="pt" />
          </el-select>
        </el-form-item>
        <el-form-item label="关联行业">
          <el-select v-model="impIndustries" multiple filterable clearable style="width: 100%" placeholder="可选">
            <el-option v-for="i in facets?.industries || []" :key="i.code" :label="i.name" :value="i.code" />
          </el-select>
        </el-form-item>
        <el-form-item label="发文机关">
          <el-input v-model="impIssuer" placeholder="可选" />
        </el-form-item>
        <el-form-item label="文号">
          <el-input v-model="impDocumentNo" placeholder="可选" />
        </el-form-item>
        <el-form-item label="官方网址">
          <el-input v-model="impSourceUrl" placeholder="可选，须为 .gov.cn / .edu.cn / .org.cn / .ac.cn 官方或科研域名" />
        </el-form-item>
        <el-form-item label="发布/截止日">
          <div class="date-pair">
            <el-date-picker v-model="impPublishedAt" type="date" value-format="YYYY-MM-DD" placeholder="发布日期" />
            <el-date-picker v-model="impDeadline" type="date" value-format="YYYY-MM-DD" placeholder="截止日期" />
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="importOpen = false">取消</el-button>
        <el-button type="primary" :loading="importing" @click="submitImport">确认导入</el-button>
      </template>
    </el-dialog>

    <!-- 维护状态与版本链弹窗（仅 admin） -->
    <el-dialog v-model="statusDialogOpen" title="维护政策状态与版本链" width="520px" destroy-on-close>
      <el-alert
        type="warning"
        :closable="false"
        show-icon
        class="dialog-alert"
        title="仅允许维护四态、截止日与版本关联；严禁修改正文内容或切换仅外链限制。"
      />
      <el-form label-width="100px">
        <el-form-item label="政策状态">
          <el-select v-model="editStatus" style="width: 100%">
            <el-option v-for="(label, val) in STATUS_LABELS" :key="val" :label="label" :value="val" />
          </el-select>
        </el-form-item>
        <el-form-item label="修订自">
          <el-select v-model="editRevisionOf" clearable filterable style="width: 100%" placeholder="可选：关联旧版政策">
            <el-option v-for="p in linkCandidates" :key="p.policy_id" :label="p.title" :value="p.policy_id" />
          </el-select>
        </el-form-item>
        <el-form-item label="替代政策">
          <el-select v-model="editSupersedes" clearable filterable style="width: 100%" placeholder="可选：关联被替代政策">
            <el-option v-for="p in linkCandidates" :key="p.policy_id" :label="p.title" :value="p.policy_id" />
          </el-select>
        </el-form-item>
        <el-form-item label="失效日期">
          <el-date-picker v-model="editEffectiveTo" type="date" value-format="YYYY-MM-DD" clearable style="width: 100%" />
        </el-form-item>
        <el-form-item label="截止日期">
          <el-date-picker v-model="editDeadline" type="date" value-format="YYYY-MM-DD" clearable style="width: 100%" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="statusDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="savingStatus" @click="saveStatus">保存</el-button>
      </template>
    </el-dialog>

    <!-- 仅外链原地上传/粘贴补齐弹窗（仅 admin） -->
    <el-dialog
      v-model="backfillDialogOpen"
      :title="backfillTarget ? `原地补齐正文 · ${cleanPolicyTitle(backfillTarget.title)}` : '原地补齐正文'"
      width="560px"
      destroy-on-close
    >
      <el-alert
        type="info"
        :closable="false"
        show-icon
        class="dialog-alert"
        title="补齐后将原地升级当前政策为「有原文正文」，保留原有记录关联并自动切分条款，支持后续自动解读与逐字引用校验。"
      />
      <el-form label-width="96px">
        <el-form-item label="补齐方式">
          <el-radio-group v-model="backfillMode" size="small">
            <el-radio-button value="file">上传文件</el-radio-button>
            <el-radio-button value="text">粘贴正文</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="backfillMode === 'file'" label="政策原文" required>
          <input
            ref="backfillFileInputRef"
            type="file"
            accept=".html,.htm,.txt,.md,.docx,.pdf"
            @change="handleBackfillFileChange"
          />
          <div v-if="backfillFile" class="muted-txt" style="margin-left: 8px">
            已选：{{ backfillFile.name }}（{{ formatBytes(backfillFile.size) }}）
          </div>
        </el-form-item>
        <el-form-item v-else label="政策正文" required>
          <el-input
            v-model="backfillRawText"
            type="textarea"
            :rows="6"
            placeholder="请粘贴来自官方门户的完整正文（至少 20 字）"
          />
        </el-form-item>
        <el-form-item label="官方链接">
          <el-input
            v-model="backfillSourceUrl"
            placeholder="可选：更新官方原文链接（.gov.cn / .edu.cn / .org.cn / .ac.cn）"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="backfillDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="backfillSubmitting" @click="submitBackfill">
          确认原地补齐
        </el-button>
      </template>
    </el-dialog>

    <ClauseDiffDrawer
      v-model="diffOpen"
      :policy-id="diffPolicyId"
      :compare-to="diffCompareTo"
      :policy-title="diffPolicyTitle"
    />
  </div>
</template>

<style scoped>
.policies-page {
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
  flex-wrap: wrap;
}

.pills-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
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
}

.pill-card.active {
  border-color: var(--blue);
  background: var(--blue-soft);
}

.pill-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--txt-sec);
}

.pill-num {
  font-size: 22px;
  font-weight: 800;
  color: var(--navy);
}

.pill-card.ok .pill-num {
  color: var(--green);
}

.pill-card.warn .pill-num {
  color: #d97706;
}

.filter-card {
  border-radius: 12px;
}

.filter-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.filter-actions {
  margin-top: 10px;
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.match-total {
  font-size: 12.5px;
  color: var(--mut);
}

.list-wrap {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 120px;
}

.policy-card {
  border-radius: 12px;
  border: 1px solid var(--line);
}

.policy-card.is-link-only {
  background: var(--amber-soft);
  border-color: var(--amber);
}

.card-top {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.card-main {
  flex: 1;
  min-width: 260px;
}

.title-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.policy-title {
  font-size: 15px;
  font-weight: 700;
  color: var(--navy);
  text-decoration: none;
}

.policy-title:hover:not(.is-static) {
  color: var(--blue);
  text-decoration: underline;
}

.meta-line {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 12.5px;
  color: var(--mut);
}

.tag-row {
  margin-top: 8px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.card-actions {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  flex-wrap: wrap;
}

.card-foot {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.detail-link,
.ext-link {
  font-size: 12.5px;
  color: var(--blue);
  text-decoration: none;
  font-weight: 600;
}

.detail-link:hover,
.ext-link:hover {
  text-decoration: underline;
}

.link-only-hint,
.muted-txt,
.sha-txt {
  font-size: 12px;
  color: var(--mut);
}

.pager-wrap {
  display: flex;
  justify-content: flex-end;
}

.drawer-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.drawer-section h4 {
  margin: 0 0 8px;
  font-size: 14px;
  color: var(--navy);
}

.kv-box,
.file-card,
.rel-card {
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 10px 12px;
  background: var(--el-fill-color-lighter);
  margin-bottom: 8px;
  font-size: 13px;
  line-height: 1.6;
}

.file-top,
.rel-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
}

.rel-title {
  font-weight: 600;
  color: var(--navy);
  margin-bottom: 4px;
}

.dialog-alert {
  margin-bottom: 12px;
  border-radius: 8px;
}

.date-pair {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  width: 100%;
}

@media (max-width: 1000px) {
  .pills-grid,
  .filter-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
