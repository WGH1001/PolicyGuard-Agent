<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { enterpriseApi } from '@/api'
import type {
  AttributeState,
  EnterpriseFacets,
  EnterpriseItem,
  IntakeMode,
  ResearchMeta,
  SmartIntakeResponse,
  SubjectType,
} from '@/api/types'
import { useProfileStore } from '@/stores/profile'
import ProfileCard from '@/components/ProfileCard.vue'

const route = useRoute()
const router = useRouter()
const profileStore = useProfileStore()

const loading = ref(false)
const loadError = ref('')
const includeArchived = ref(false)
const subjectFilter = ref<'all' | SubjectType>('all')
const items = ref<EnterpriseItem[]>([])
const usedCount = ref(0)
const archivedCount = ref(0)
const confirmedGuideName = ref<string | null>(null)
const confirmedGuideSubjectType = ref<SubjectType>('enterprise')

function emptyResearchMeta(): ResearchMeta {
  return {
    institution: '',
    leader_name: '',
    leader_title: '',
    research_fields: [],
    academic_roles: [],
    prior_projects: [],
    awards: [],
    collab_enterprises: [],
    secondary_regions: [],
  }
}

function buildResearchMetaPayload(rm: ResearchMeta): ResearchMeta {
  return {
    institution: (rm.institution || '').trim() || null,
    leader_name: (rm.leader_name || '').trim() || null,
    leader_title: (rm.leader_title || '').trim() || null,
    research_fields: [...(rm.research_fields || [])],
    academic_roles: [...(rm.academic_roles || [])],
    prior_projects: [...(rm.prior_projects || [])],
    awards: [...(rm.awards || [])],
    collab_enterprises: [...(rm.collab_enterprises || [])],
    secondary_regions: [...(rm.secondary_regions || [])],
  }
}

const filteredItems = computed<EnterpriseItem[]>(() => {
  if (subjectFilter.value === 'all') return items.value
  return items.value.filter((it) => (it.subject_type || 'enterprise') === subjectFilter.value)
})

function defaultResearchIndustryCode(): string {
  const list = facets.value.industries || []
  if (list.some((i) => i.code === 'M73')) return 'M73'
  if (list.some((i) => i.code === 'I65')) return 'I65'
  return list[0]?.code || ''
}

const facets = ref<EnterpriseFacets>({
  regions: [],
  industries: [],
  scales: [],
  policy_types: [],
  qualifications: [],
  keywords: [],
})

const activeItem = computed(
  () => items.value.find((it) => it.is_active && !it.archived_at) || profileStore.activeProfile,
)

function extractErrorMessage(err: unknown, fallback: string): string {
  const resp = (err as { response?: { data?: { detail?: unknown } } })?.response
  const detail = resp?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail
  if (detail && typeof detail === 'object') {
    const msg = (detail as { message?: string }).message
    if (typeof msg === 'string' && msg.trim()) return msg
  }
  if (err instanceof Error && err.message) return err.message
  return fallback
}

function formatTime(raw?: string | null): string {
  if (!raw) return '—'
  return raw.replace('T', ' ').slice(0, 16)
}

function modeLabel(mode: IntakeMode): string {
  if (mode === 'llm') return '内网模型抽取'
  if (mode === 'dictionary_fallback') return '字典兜底'
  return '字典匹配'
}

function modeTagType(mode: IntakeMode): 'success' | 'warning' | 'info' {
  if (mode === 'llm') return 'success'
  if (mode === 'dictionary_fallback') return 'warning'
  return 'info'
}

function fallbackReasonLabel(reason: string | null): string {
  if (!reason) return ''
  if (reason === 'llm_timeout') return '模型响应超时，已自动切回字典匹配。'
  if (reason === 'sensitive_output_rejected') return '抽取结果包含受限字段，已拒绝并切回字典匹配。'
  if (reason === 'strict_inner_policy_blocked') return '当前环境受内网模型白名单限制，已切回字典匹配。'
  if (reason.startsWith('invalid_llm_output')) return '模型返回格式未通过校验，已切回字典匹配。'
  return '模型服务暂不可用，已自动切回字典匹配。'
}

function attrStateLabel(state?: AttributeState | string): string {
  if (state === 'KNOWN') return '已知'
  if (state === 'NOT_APPLICABLE') return '不适用'
  return '待补充'
}

function attrStateType(state?: AttributeState | string): 'success' | 'warning' | 'info' {
  if (state === 'KNOWN') return 'success'
  if (state === 'NOT_APPLICABLE') return 'info'
  return 'warning'
}

async function fetchFacets(): Promise<void> {
  try {
    facets.value = await enterpriseApi.facets()
  } catch {
    // 非阻塞：主列表仍会提示错误
  }
}

async function fetchList(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const res = await enterpriseApi.list(includeArchived.value)
    items.value = res.items
    usedCount.value = res.used
    archivedCount.value = res.archived_count
    const foundActive = res.items.find((it) => it.is_active && !it.archived_at) || null
    if (!includeArchived.value || foundActive) {
      profileStore.setActive(foundActive)
    } else {
      await profileStore.fetchActive()
    }
  } catch (err) {
    loadError.value = extractErrorMessage(err, '加载企业档案列表失败')
  } finally {
    loading.value = false
  }
}

// ---------------------------------------------------------------------------
// 智能建档（公开文件阅后即焚 / 公开官网抓取 / 简介文本 → 人工核对 → 保存/确认）
// ---------------------------------------------------------------------------
const intakeVisible = ref(false)
const intakeLoading = ref(false)
const intakeSaving = ref(false)
const intakeInputMode = ref<'file' | 'url' | 'text'>('file')
const intakeFile = ref<File | null>(null)
const intakeFileInputRef = ref<HTMLInputElement | null>(null)
const intakeForm = reactive({
  subject_type: 'enterprise' as SubjectType,
  name: '',
  intro: '',
  source_url: '',
})
const intakeUsedIntro = ref(false)
const intakeResult = ref<SmartIntakeResponse | null>(null)
const intakeSourceNotice = computed(() => {
  if (!intakeResult.value) return ''
  const inputSrc = intakeResult.value.provenance?.input_source
  if (inputSrc === 'file_upload') {
    return '数据来源：基于上传的公开介绍文件提取（原文件已阅后即焚即时销毁，未落盘保存），请人工核对后确认入库。'
  }
  if (inputSrc === 'official_url') {
    return '数据来源：基于公开官网 / 主页链接抓取并脱敏抽取，请人工核对后确认入库。'
  }
  if (intakeUsedIntro.value) {
    return '数据来源：基于用户粘贴的公开简介 / 官网摘要抽取，请人工核对后确认入库。'
  }
  if (intakeResult.value.provenance?.source === 'tenant_enterprise') {
    return '数据来源：命中本租户已有企业档案草稿，请核对最新信息后确认。'
  }
  return '数据来源：未提供公开简介，仅按企业名称推断（建议补充官网公开简介或人工核对）。'
})
const draftEdit = reactive({
  subject_type: 'enterprise' as SubjectType,
  name: '',
  region_code: '' as string | null,
  industry_code: '' as string | null,
  scale: '' as string | null,
  policy_types: [] as string[],
  qualifications: [] as string[],
  keywords: [] as string[],
  research_meta: emptyResearchMeta(),
  activateAfterSave: true,
})

function handleIntakeFileChange(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const f = input.files?.[0] || null
  if (!f) {
    intakeFile.value = null
    return
  }
  if (!/\.(pdf|docx|txt|md|png|jpe?g)$/i.test(f.name)) {
    ElMessage.error('仅支持 .pdf / .docx / .txt / .md / .png / .jpg / .jpeg 格式的公开介绍文件')
    input.value = ''
    intakeFile.value = null
    return
  }
  intakeFile.value = f
}

function clearIntakeFile(): void {
  intakeFile.value = null
  if (intakeFileInputRef.value) intakeFileInputRef.value.value = ''
}

function openSmartIntake(prefillName?: unknown): void {
  const cleanPrefill = typeof prefillName === 'string' ? prefillName : ''
  intakeForm.subject_type = 'enterprise'
  intakeForm.name = cleanPrefill
  intakeForm.intro = ''
  intakeForm.source_url = ''
  intakeInputMode.value = cleanPrefill ? 'text' : 'file'
  clearIntakeFile()
  intakeUsedIntro.value = false
  intakeResult.value = null
  intakeVisible.value = true
}

function applyIntakeDraftResult(res: SmartIntakeResponse, targetSubject: SubjectType): void {
  const effSubject: SubjectType =
    res.draft.subject_type === 'research_team' || targetSubject === 'research_team'
      ? 'research_team'
      : 'enterprise'
  intakeResult.value = res
  draftEdit.subject_type = effSubject
  draftEdit.name = res.draft.name
  draftEdit.region_code = res.draft.region_code || ''
  draftEdit.industry_code =
    res.draft.industry_code || (effSubject === 'research_team' ? defaultResearchIndustryCode() : '')
  draftEdit.scale = effSubject === 'research_team' ? '' : (res.draft.scale || '')
  draftEdit.policy_types = [...(res.draft.policy_types || [])]
  draftEdit.qualifications = [...(res.draft.qualifications || [])]
  draftEdit.keywords = [...(res.draft.keywords || [])]
  const rm = res.draft.research_meta
  if (effSubject === 'research_team') {
    draftEdit.research_meta = {
      institution: rm?.institution || res.draft.name || '',
      leader_name: rm?.leader_name || '',
      leader_title: rm?.leader_title || '',
      research_fields: rm?.research_fields?.length ? [...rm.research_fields] : [...(res.draft.keywords || [])],
      academic_roles: [...(rm?.academic_roles || [])],
      prior_projects: [...(rm?.prior_projects || [])],
      awards: [...(rm?.awards || [])],
      collab_enterprises: [...(rm?.collab_enterprises || [])],
      secondary_regions: [...(rm?.secondary_regions || [])],
    }
  } else {
    draftEdit.research_meta = emptyResearchMeta()
  }
  draftEdit.activateAfterSave = !activeItem.value
}

async function runSmartIntake(): Promise<void> {
  const cleanName = intakeForm.name.trim()
  const cleanIntro = intakeForm.intro.trim()
  const cleanUrl = intakeForm.source_url.trim()
  const targetSubject = intakeForm.subject_type

  if (intakeInputMode.value === 'file') {
    if (!intakeFile.value) {
      ElMessage.warning('请先选择待解析的公开介绍文件（PDF / Word / 文本 / 图片）')
      return
    }
    intakeLoading.value = true
    try {
      const fd = new FormData()
      fd.append('file', intakeFile.value)
      fd.append('subject_type', targetSubject)
      if (cleanName) fd.append('name', cleanName)
      const res = await enterpriseApi.smartIntakeUpload(fd)
      intakeUsedIntro.value = true
      applyIntakeDraftResult(res, targetSubject)
    } catch (err) {
      ElMessage.error(extractErrorMessage(err, '文件解析与智能建档失败'))
    } finally {
      intakeLoading.value = false
    }
    return
  }

  if (intakeInputMode.value === 'url') {
    if (!cleanUrl) {
      ElMessage.warning('请先粘贴企业官网或高校实验室公开主页链接')
      return
    }
    intakeLoading.value = true
    try {
      const res = await enterpriseApi.smartIntake({
        name: cleanName || null,
        source_url: cleanUrl,
        subject_type: targetSubject,
      })
      intakeUsedIntro.value = true
      applyIntakeDraftResult(res, targetSubject)
    } catch (err) {
      ElMessage.error(extractErrorMessage(err, '官网链接抓取与智能建档失败'))
    } finally {
      intakeLoading.value = false
    }
    return
  }

  if (!cleanName && !cleanIntro) {
    ElMessage.warning(targetSubject === 'research_team' ? '请先输入团队或机构名称，或粘贴公开简介' : '请先输入企业名称，或粘贴公开简介')
    return
  }
  const usedIntro = Boolean(cleanIntro)
  intakeLoading.value = true
  try {
    const res = await enterpriseApi.smartIntake({
      name: cleanName || null,
      intro: cleanIntro || null,
      subject_type: targetSubject,
    })
    intakeUsedIntro.value = usedIntro
    applyIntakeDraftResult(res, targetSubject)
  } catch (err) {
    ElMessage.error(extractErrorMessage(err, '智能建档解析失败'))
  } finally {
    intakeLoading.value = false
  }
}

async function saveFromIntake(confirmNow: boolean): Promise<void> {
  const cleanName = draftEdit.name.trim()
  const isResearch = draftEdit.subject_type === 'research_team'
  if (!cleanName) {
    ElMessage.warning(isResearch ? '科研团队/机构名称不能为空' : '企业名称不能为空')
    return
  }
  const effIndustry = draftEdit.industry_code || (isResearch ? defaultResearchIndustryCode() : '')
  if (confirmNow && (!draftEdit.region_code || !effIndustry)) {
    ElMessage.warning('确认画像时必须选择所在地区与所属领域/行业')
    return
  }
  const rmPayload = isResearch ? buildResearchMetaPayload(draftEdit.research_meta) : null
  intakeSaving.value = true
  try {
    const created = await enterpriseApi.create({
      name: cleanName,
      subject_type: draftEdit.subject_type,
      region_code: draftEdit.region_code || null,
      industry_code: effIndustry || null,
      scale: isResearch ? null : (draftEdit.scale || null),
      policy_types: draftEdit.policy_types,
      qualifications: draftEdit.qualifications,
      keywords: draftEdit.keywords,
      research_meta: rmPayload,
    })
    let latest = created
    if (confirmNow) {
      latest = await enterpriseApi.confirmProfile(created.id, {
        subject_type: draftEdit.subject_type,
        region_code: draftEdit.region_code as string,
        industry_code: effIndustry || null,
        scale: isResearch ? null : (draftEdit.scale || null),
        policy_types: draftEdit.policy_types,
        qualifications: draftEdit.qualifications,
        keywords: draftEdit.keywords,
        research_meta: rmPayload,
      })
    }
    if (draftEdit.activateAfterSave) {
      latest = await enterpriseApi.activate(created.id)
      profileStore.setActive(latest)
    }
    intakeVisible.value = false
    if (confirmNow) {
      confirmedGuideName.value = cleanName
      confirmedGuideSubjectType.value = draftEdit.subject_type
    }
    ElMessage.success(confirmNow ? '主体画像已保存并确认' : '主体草稿已保存，请稍后人工确认画像')
    await fetchList()
  } catch (err) {
    ElMessage.error(extractErrorMessage(err, '保存主体档案失败'))
  } finally {
    intakeSaving.value = false
  }
}

// ---------------------------------------------------------------------------
// 新建 / 编辑 / 确认画像弹窗（纯 JSON，不含敏感字段与文件上传）
// ---------------------------------------------------------------------------
const editorVisible = ref(false)
const editorSaving = ref(false)
const editingId = ref<number | null>(null)
const editorForm = reactive({
  subject_type: 'enterprise' as SubjectType,
  name: '',
  region_code: '' as string,
  industry_code: '' as string,
  scale: '' as string,
  policy_types: [] as string[],
  qualifications: [] as string[],
  keywords: [] as string[],
  research_meta: emptyResearchMeta(),
})

function openCreateDialog(): void {
  editingId.value = null
  editorForm.subject_type = 'enterprise'
  editorForm.name = ''
  editorForm.region_code = ''
  editorForm.industry_code = ''
  editorForm.scale = ''
  editorForm.policy_types = []
  editorForm.qualifications = []
  editorForm.keywords = []
  editorForm.research_meta = emptyResearchMeta()
  editorVisible.value = true
}

function openEditDialog(row: EnterpriseItem): void {
  editingId.value = row.id
  editorForm.subject_type = row.subject_type === 'research_team' ? 'research_team' : 'enterprise'
  editorForm.name = row.name
  editorForm.region_code = row.region_code || ''
  editorForm.industry_code = row.industry_code || ''
  editorForm.scale = row.scale || ''
  editorForm.policy_types = [...(row.policy_types || [])]
  editorForm.qualifications = [...(row.qualifications || [])]
  editorForm.keywords = [...(row.keywords || [])]
  const rm = row.research_meta
  editorForm.research_meta = {
    institution: rm?.institution || '',
    leader_name: rm?.leader_name || '',
    leader_title: rm?.leader_title || '',
    research_fields: [...(rm?.research_fields || [])],
    academic_roles: [...(rm?.academic_roles || [])],
    prior_projects: [...(rm?.prior_projects || [])],
    awards: [...(rm?.awards || [])],
    collab_enterprises: [...(rm?.collab_enterprises || [])],
    secondary_regions: [...(rm?.secondary_regions || [])],
  }
  editorVisible.value = true
}

async function submitEditor(confirmNow: boolean): Promise<void> {
  const cleanName = editorForm.name.trim()
  const isResearch = editorForm.subject_type === 'research_team'
  if (!cleanName) {
    ElMessage.warning(isResearch ? '请填写科研团队/机构名称' : '请填写企业名称')
    return
  }
  const effIndustry = editorForm.industry_code || (isResearch ? defaultResearchIndustryCode() : '')
  if (confirmNow && (!editorForm.region_code || !effIndustry)) {
    ElMessage.warning('确认画像时必须选择所在地区与所属领域/行业')
    return
  }
  const rmPayload = isResearch ? buildResearchMetaPayload(editorForm.research_meta) : null
  editorSaving.value = true
  try {
    let targetId = editingId.value
    if (targetId === null) {
      const created = await enterpriseApi.create({
        name: cleanName,
        subject_type: editorForm.subject_type,
        region_code: editorForm.region_code || null,
        industry_code: effIndustry || null,
        scale: isResearch ? null : (editorForm.scale || null),
        policy_types: editorForm.policy_types,
        qualifications: editorForm.qualifications,
        keywords: editorForm.keywords,
        research_meta: rmPayload,
      })
      targetId = created.id
    } else {
      await enterpriseApi.update(targetId, {
        name: cleanName,
        subject_type: editorForm.subject_type,
        region_code: editorForm.region_code || null,
        industry_code: effIndustry || null,
        scale: isResearch ? null : (editorForm.scale || null),
        policy_types: editorForm.policy_types,
        qualifications: editorForm.qualifications,
        keywords: editorForm.keywords,
        research_meta: rmPayload,
      })
    }
    if (confirmNow && targetId !== null) {
      await enterpriseApi.confirmProfile(targetId, {
        subject_type: editorForm.subject_type,
        region_code: editorForm.region_code,
        industry_code: effIndustry || null,
        scale: isResearch ? null : (editorForm.scale || null),
        policy_types: editorForm.policy_types,
        qualifications: editorForm.qualifications,
        keywords: editorForm.keywords,
        research_meta: rmPayload,
      })
    }
    editorVisible.value = false
    if (confirmNow) {
      confirmedGuideName.value = cleanName
      confirmedGuideSubjectType.value = editorForm.subject_type
    }
    ElMessage.success(confirmNow ? '画像已保存并确认' : '主体档案已保存')
    await fetchList()
  } catch (err) {
    ElMessage.error(extractErrorMessage(err, '保存失败'))
  } finally {
    editorSaving.value = false
  }
}

// ---------------------------------------------------------------------------
// 激活切换 / 归档（二次确认）
// ---------------------------------------------------------------------------
async function handleActivate(row: EnterpriseItem): Promise<void> {
  if (row.is_active) return
  try {
    const tip = activeItem.value
      ? `确定将「${row.name}」设为当前激活画像？原激活企业「${activeItem.value.name}」将自动取消激活。`
      : `确定将「${row.name}」设为当前激活画像？`
    await ElMessageBox.confirm(tip, '切换激活画像', {
      confirmButtonText: '确认激活',
      cancelButtonText: '取消',
      type: 'info',
    })
  } catch {
    return
  }
  try {
    const updated = await enterpriseApi.activate(row.id)
    profileStore.setActive(updated)
    ElMessage.success(`已激活「${row.name}」`)
    await fetchList()
  } catch (err) {
    ElMessage.error(extractErrorMessage(err, '切换激活画像失败'))
  }
}

async function handleArchive(row: EnterpriseItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `归档后「${row.name}」将移入已归档列表，且不可再编辑或激活（历史审计记录仍保留）。确定归档？`,
      '归档企业档案',
      {
        confirmButtonText: '确认归档',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  try {
    await enterpriseApi.archive(row.id)
    ElMessage.success(`已归档「${row.name}」`)
    await fetchList()
  } catch (err) {
    ElMessage.error(extractErrorMessage(err, '归档失败'))
  }
}

watch(includeArchived, () => {
  void fetchList()
})

watch(
  () => route.query.action,
  (action) => {
    if (action === 'smart-intake') {
      const qName = typeof route.query.name === 'string' ? route.query.name.trim() : ''
      openSmartIntake(qName)
      void router.replace({ path: '/enterprises' })
    }
  },
)

onMounted(async () => {
  await Promise.all([fetchFacets(), fetchList()])
  if (route.query.action === 'smart-intake') {
    const qName = typeof route.query.name === 'string' ? route.query.name.trim() : ''
    openSmartIntake(qName)
    void router.replace({ path: '/enterprises' })
  }
})
</script>

<template>
  <div class="enterprises-page">
    <div class="page-head">
      <div>
        <h2>主体画像</h2>
        <p>一次建档、长期跟踪。同一租户按需维护多份企业或高校科研团队档案，同时仅激活 1 个用于后续政策匹配。</p>
      </div>

      <div class="head-actions">
        <el-button type="primary" @click="openSmartIntake()">
          智能建档
        </el-button>
        <el-button @click="openCreateDialog">
          新建主体
        </el-button>
      </div>
    </div>

    <!-- 画像确认后快捷引导前往政策匹配雷达 -->
    <el-alert
      v-if="confirmedGuideName"
      type="success"
      show-icon
      :closable="true"
      class="confirm-guide-alert"
      @close="confirmedGuideName = null"
    >
      <template #title>
        <div class="confirm-guide-row">
          <span>
            「{{ confirmedGuideName }}」{{
              confirmedGuideSubjectType === 'research_team' ? '科研团队' : '企业'
            }}画像已确认完成，可立即查看匹配的政策清单。
          </span>
          <el-button type="primary" size="small" @click="router.push('/matches')">
            前往政策匹配雷达 →
          </el-button>
        </div>
      </template>
    </el-alert>

    <!-- 档案计数栏 -->
    <el-card shadow="never" class="quota-card">
      <div class="quota-row" style="margin-bottom: 0">
        <div class="quota-info">
          <span class="quota-label">当前租户档案</span>
          <span class="quota-num">有效 {{ usedCount }} 个</span>
          <span class="quota-sub">（另有已归档 {{ archivedCount }} 个，不计入有效列表）</span>
        </div>
        <div class="quota-controls">
          <el-radio-group v-model="subjectFilter" size="small">
            <el-radio-button value="all">全部</el-radio-button>
            <el-radio-button value="enterprise">企业</el-radio-button>
            <el-radio-button value="research_team">高校科研团队</el-radio-button>
          </el-radio-group>
          <el-switch
            v-model="includeArchived"
            inline-prompt
            active-text="含归档"
            inactive-text="仅有效"
          />
          <el-button size="small" plain :loading="loading" @click="fetchList">刷新</el-button>
        </div>
      </div>
    </el-card>

    <el-alert
      v-if="loadError"
      type="error"
      show-icon
      :closable="false"
      :title="loadError"
    >
      <template #default>
        <el-button size="small" type="primary" link @click="fetchList">重试加载</el-button>
      </template>
    </el-alert>

    <!-- 当前激活画像 -->
    <ProfileCard
      v-if="activeItem"
      :item="activeItem"
      :region-options="facets.regions"
      @edit="openEditDialog"
      @activate="handleActivate"
      @archive="handleArchive"
    />

    <!-- 主体档案列表 -->
    <el-card shadow="never" class="list-card">
      <template #header>
        <div class="card-head">
          <span>企业 / 高校科研团队档案列表</span>
          <span class="card-sub">仅展示当前租户数据，跨租户完全隔离</span>
        </div>
      </template>

      <div v-loading="loading">
        <el-empty
          v-if="!loading && !loadError && filteredItems.length === 0"
          description="当前筛选下暂无档案，可点击「智能建档」或「新建」快速录入。"
        >
          <el-button type="primary" @click="openSmartIntake()">立即智能建档</el-button>
        </el-empty>

        <el-table v-else :data="filteredItems" stripe style="width: 100%">
          <el-table-column label="主体名称" min-width="210">
            <template #default="{ row }">
              <div class="name-cell">
                <span class="name-text">{{ row.name }}</span>
                <el-tag v-if="row.is_active && !row.archived_at" type="primary" effect="dark" size="small">
                  激活中
                </el-tag>
                <el-tag v-if="row.archived_at" type="info" effect="plain" size="small">
                  已归档
                </el-tag>
              </div>
            </template>
          </el-table-column>

          <el-table-column label="主体类型" width="115">
            <template #default="{ row }">
              <el-tag
                :type="row.subject_type === 'research_team' ? 'success' : 'info'"
                size="small"
                effect="light"
              >
                {{ row.subject_type === 'research_team' ? '科研团队' : '企业' }}
              </el-tag>
            </template>
          </el-table-column>

          <el-table-column label="地区" min-width="120">
            <template #default="{ row }">{{ row.region_name || '待补充' }}</template>
          </el-table-column>

          <el-table-column label="行业" min-width="170">
            <template #default="{ row }">{{ row.industry_name || '待补充' }}</template>
          </el-table-column>

          <el-table-column label="规模" width="105">
            <template #default="{ row }">
              <span v-if="row.subject_type === 'research_team'" class="muted-text">—</span>
              <span v-else>{{ row.scale || '待补充' }}</span>
            </template>
          </el-table-column>

          <el-table-column label="已有资质 / 研究方向" min-width="190">
            <template #default="{ row }">
              <template v-if="row.subject_type === 'research_team'">
                <div v-if="row.research_meta?.research_fields?.length" class="table-tags">
                  <el-tag
                    v-for="field in row.research_meta.research_fields.slice(0, 2)"
                    :key="field"
                    size="small"
                    type="primary"
                    effect="plain"
                  >
                    {{ field }}
                  </el-tag>
                  <el-tag
                    v-if="row.research_meta.research_fields.length > 2"
                    size="small"
                    type="info"
                    effect="plain"
                  >
                    +{{ row.research_meta.research_fields.length - 2 }}
                  </el-tag>
                </div>
                <span v-else class="muted-text">—</span>
              </template>
              <template v-else>
                <div v-if="row.qualifications?.length" class="table-tags">
                  <el-tag v-for="q in row.qualifications.slice(0, 3)" :key="q" size="small" type="success" effect="light">
                    {{ q }}
                  </el-tag>
                  <el-tag v-if="row.qualifications.length > 3" size="small" type="info" effect="plain">
                    +{{ row.qualifications.length - 3 }}
                  </el-tag>
                </div>
                <span v-else class="muted-text">待补充</span>
              </template>
            </template>
          </el-table-column>

          <el-table-column label="画像状态" width="110">
            <template #default="{ row }">
              <el-tag
                :type="row.profile_status === 'confirmed' ? 'success' : 'warning'"
                size="small"
                effect="plain"
              >
                {{ row.profile_status === 'confirmed' ? '已确认' : '待确认' }}
              </el-tag>
            </template>
          </el-table-column>

          <el-table-column label="更新时间" width="176">
            <template #default="{ row }">
              <span class="updated-time-cell">{{ formatTime(row.updated_at) }}</span>
            </template>
          </el-table-column>

          <el-table-column label="操作" width="220" fixed="right">
            <template #default="{ row }">
              <template v-if="!row.archived_at">
                <el-button size="small" link type="primary" @click="openEditDialog(row)">
                  编辑/确认
                </el-button>
                <el-button
                  v-if="!row.is_active"
                  size="small"
                  link
                  type="success"
                  @click="handleActivate(row)"
                >
                  激活
                </el-button>
                <el-button size="small" link type="danger" @click="handleArchive(row)">
                  归档
                </el-button>
              </template>
              <span v-else class="muted-text">已归档</span>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </el-card>

    <div class="disclaimer-bar">
      免责说明：本模块仅用于维护企业轻量订阅画像，不采集财务报表、研发辅助账、员工明细、社保记录、审计报告或证件/申报材料原件，不构成申报资格认定，不承诺申报结果。
    </div>

    <!-- 智能建档弹窗（公开文件阅后即焚 / 官网链接 / 简介文本三通道） -->
    <el-dialog
      v-model="intakeVisible"
      title="智能建档（轻量画像草稿）"
      width="760px"
      :close-on-click-modal="false"
      destroy-on-close
    >
      <el-alert
        type="warning"
        show-icon
        :closable="false"
        :title="
          intakeForm.subject_type === 'research_team'
            ? '仅填写公开学术与团队信息，严禁输入手机号、邮箱、出生日期、身份证号、住址或财务/合同原件。'
            : '隐私边界：请仅填写企业名称与公开简介，严禁输入财务报表、工资社保、员工明细、身份证/银行账号或申报材料原件。'
        "
        class="dialog-alert"
      />

      <el-form label-position="top">
        <div class="two-col">
          <el-form-item label="主体类型">
            <el-radio-group v-model="intakeForm.subject_type" size="small">
              <el-radio-button value="enterprise">企业</el-radio-button>
              <el-radio-button value="research_team">高校科研团队</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <el-form-item label="输入方式">
            <el-radio-group v-model="intakeInputMode" size="small">
              <el-radio-button value="file">上传公开介绍文件</el-radio-button>
              <el-radio-button value="url">粘贴官网 / 主页链接</el-radio-button>
              <el-radio-button value="text">粘贴简介文本</el-radio-button>
            </el-radio-group>
          </el-form-item>
        </div>

        <el-form-item
          :label="
            intakeForm.subject_type === 'research_team'
              ? (intakeInputMode === 'text' ? '科研团队 / 机构名称' : '科研团队 / 机构名称（可选，留空自动识别）')
              : (intakeInputMode === 'text' ? '企业名称' : '企业名称（可选，留空自动识别）')
          "
        >
          <el-input
            v-model="intakeForm.name"
            maxlength="256"
            :placeholder="intakeForm.subject_type === 'research_team' ? '例如：北京交通大学工业互联网安全研究中心' : '例如：北京双湃智安'"
            clearable
            @keyup.enter="runSmartIntake"
          />
        </el-form-item>

        <el-form-item v-if="intakeInputMode === 'file'" label="上传公开介绍文件（PDF / Word / 文本 / 图片）" required>
          <div class="intake-upload-box">
            <input
              ref="intakeFileInputRef"
              type="file"
              accept=".pdf,.docx,.txt,.md,.png,.jpg,.jpeg"
              @change="handleIntakeFileChange"
            />
            <div v-if="intakeFile" class="intake-file-meta">
              <span>已选文件：<strong>{{ intakeFile.name }}</strong>（{{ Math.max(1, Math.round(intakeFile.size / 1024)) }} KB）</span>
              <el-button size="small" link type="danger" @click="clearIntakeFile">清除</el-button>
            </div>
            <div class="intake-upload-tip">
              文件仅在内存中提取公开信息并即时销毁，不落盘保存；企查查等需登录网站请上传其导出的公开简介 PDF
            </div>
          </div>
        </el-form-item>

        <el-form-item v-else-if="intakeInputMode === 'url'" label="公开官网 / 高校实验室主页链接" required>
          <el-input
            v-model="intakeForm.source_url"
            maxlength="1024"
            placeholder="例如：https://www.example.com/about 或高校课题组/实验室公开主页"
            clearable
            @keyup.enter="runSmartIntake"
          />
          <div class="intake-upload-tip" style="margin-top: 6px">
            支持普通公网企业官网与高校主页；若遇登录墙或反爬拦截，请切换「上传公开介绍文件」或「粘贴简介文本」。
          </div>
        </el-form-item>

        <el-form-item v-else label="公开简介 / 官网摘要（可选）">
          <el-input
            v-model="intakeForm.intro"
            type="textarea"
            :rows="4"
            placeholder="可粘贴官网公开简介或科研团队公开介绍，用于辅助识别地区、行业、资质与关键词"
          />
        </el-form-item>

        <el-form-item>
          <el-button type="primary" :loading="intakeLoading" @click="runSmartIntake">
            {{
              intakeInputMode === 'file'
                ? '解析文件并生成画像草稿'
                : intakeInputMode === 'url'
                  ? '抓取链接并生成画像草稿'
                  : '生成画像草稿'
            }}
          </el-button>
        </el-form-item>
      </el-form>

      <template v-if="intakeResult">
        <el-divider />
        <div class="draft-head">
          <div class="draft-mode">
            <span>解析方式：</span>
            <el-tag :type="modeTagType(intakeResult.mode)" effect="dark" size="small">
              {{ modeLabel(intakeResult.mode) }}
            </el-tag>
          </div>
          <span v-if="intakeResult.needs_confirmation" class="confirm-hint">
            需要人工确认后才入库
          </span>
        </div>

        <el-alert
          :type="intakeUsedIntro ? 'success' : 'warning'"
          show-icon
          :closable="false"
          :title="intakeSourceNotice"
          class="dialog-alert"
        />

        <el-alert
          v-if="intakeResult.fallback_reason"
          type="info"
          show-icon
          :closable="false"
          :title="fallbackReasonLabel(intakeResult.fallback_reason)"
          class="dialog-alert"
        />

        <div class="draft-attr-row">
          <span v-for="k in ['region_code', 'industry_code', 'scale', 'policy_types', 'qualifications', 'keywords']" :key="k" class="draft-attr-item">
            <span>{{ { region_code: '地区', industry_code: '行业', scale: '规模', policy_types: '政策类型', qualifications: '已有资质', keywords: '关键词' }[k] }}</span>
            <el-tag :type="attrStateType(intakeResult.attribute_status[k])" size="small" effect="plain">
              {{ attrStateLabel(intakeResult.attribute_status[k]) }}
            </el-tag>
          </span>
        </div>

        <el-form label-position="top" class="draft-form">
          <el-form-item label="主体类型">
            <el-radio-group v-model="draftEdit.subject_type" size="small">
              <el-radio-button value="enterprise">企业</el-radio-button>
              <el-radio-button value="research_team">高校科研团队</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <div class="two-col">
            <el-form-item :label="draftEdit.subject_type === 'research_team' ? '科研团队 / 机构名称' : '企业名称'">
              <el-input v-model="draftEdit.name" maxlength="256" />
            </el-form-item>
            <el-form-item v-if="draftEdit.subject_type !== 'research_team'" label="企业规模（可选）">
              <el-select v-model="draftEdit.scale" clearable placeholder="待补充" style="width: 100%">
                <el-option v-for="s in facets.scales" :key="s" :label="s" :value="s" />
              </el-select>
            </el-form-item>
            <el-form-item v-else label="依托高校 / 科研机构（公开）">
              <el-input v-model="draftEdit.research_meta.institution" maxlength="256" placeholder="例如：北京交通大学工业互联网安全研究中心" />
            </el-form-item>
          </div>
          <div v-if="draftEdit.subject_type === 'research_team'" class="two-col">
            <el-form-item label="带头人姓名（公开，可选）">
              <el-input v-model="draftEdit.research_meta.leader_name" maxlength="64" placeholder="例如：陶耀东" />
            </el-form-item>
            <el-form-item label="带头人职称/职务（公开，可选）">
              <el-input v-model="draftEdit.research_meta.leader_title" maxlength="128" placeholder="例如：教授 / 研究员" />
            </el-form-item>
          </div>
          <div class="two-col">
            <el-form-item label="所在地区（确认时必填）" required>
              <el-select v-model="draftEdit.region_code" clearable filterable placeholder="请选择地区" style="width: 100%">
                <el-option v-for="r in facets.regions" :key="r.code" :label="r.name" :value="r.code" />
              </el-select>
            </el-form-item>
            <el-form-item :label="draftEdit.subject_type === 'research_team' ? '所属学科/领域（科研团队可默认科学研究）' : '所属行业（确认时必填）'" :required="draftEdit.subject_type !== 'research_team'">
              <el-select v-model="draftEdit.industry_code" clearable filterable placeholder="请选择标准行业" style="width: 100%">
                <el-option v-for="i in facets.industries" :key="i.code" :label="i.name" :value="i.code" />
              </el-select>
            </el-form-item>
          </div>
          <template v-if="draftEdit.subject_type === 'research_team'">
            <el-form-item label="核心研究方向（公开标签，可回车新增）">
              <el-select v-model="draftEdit.research_meta.research_fields" multiple clearable filterable allow-create default-first-option placeholder="例如：工业互联网安全、工控安全、工业软件" style="width: 100%" />
            </el-form-item>
            <el-form-item label="协同关联地区（跨区域产学研匹配，可选）">
              <el-select v-model="draftEdit.research_meta.secondary_regions" multiple clearable filterable placeholder="选择协同落地省市" style="width: 100%">
                <el-option v-for="r in facets.regions" :key="r.code" :label="r.name" :value="r.code" />
              </el-select>
            </el-form-item>
            <el-form-item label="产学研协同企业（公开名称，可选）">
              <el-select v-model="draftEdit.research_meta.collab_enterprises" multiple clearable filterable allow-create default-first-option placeholder="例如：北京双湃智安科技有限公司" style="width: 100%" />
            </el-form-item>
            <el-form-item label="代表性公开纵向项目（名称/类别摘要，可选）">
              <el-select v-model="draftEdit.research_meta.prior_projects" multiple clearable filterable allow-create default-first-option placeholder="输入公开纵向项目名称后回车" style="width: 100%" />
            </el-form-item>
            <div class="two-col">
              <el-form-item label="公开学术/联盟任职（可选）">
                <el-select v-model="draftEdit.research_meta.academic_roles" multiple clearable filterable allow-create default-first-option placeholder="输入公开学术兼职后回车" style="width: 100%" />
              </el-form-item>
              <el-form-item label="代表性科技奖励与荣誉（可选）">
                <el-select v-model="draftEdit.research_meta.awards" multiple clearable filterable allow-create default-first-option placeholder="输入省部级/国家级奖项后回车" style="width: 100%" />
              </el-form-item>
            </div>
          </template>
          <el-form-item label="关注政策类型（可选）">
            <el-select v-model="draftEdit.policy_types" multiple clearable filterable allow-create default-first-option placeholder="选择或输入关注的政策类型" style="width: 100%">
              <el-option v-for="pt in facets.policy_types" :key="pt" :label="pt" :value="pt" />
            </el-select>
          </el-form-item>
          <el-form-item label="已有资质（可选）">
            <el-select v-model="draftEdit.qualifications" multiple clearable filterable allow-create default-first-option placeholder="选择或输入已有资质" style="width: 100%">
              <el-option v-for="q in facets.qualifications" :key="q" :label="q" :value="q" />
            </el-select>
          </el-form-item>
          <el-form-item label="核心关键词（可选）">
            <el-select v-model="draftEdit.keywords" multiple clearable filterable allow-create default-first-option placeholder="选择或输入业务关键词" style="width: 100%">
              <el-option v-for="kw in facets.keywords" :key="kw" :label="kw" :value="kw" />
            </el-select>
          </el-form-item>
          <el-form-item>
            <el-switch
              v-model="draftEdit.activateAfterSave"
              active-text="保存后立即设为当前激活画像"
              inactive-text="暂不切换当前激活画像"
            />
          </el-form-item>
        </el-form>
      </template>

      <template #footer>
        <el-button @click="intakeVisible = false">取消</el-button>
        <template v-if="intakeResult">
          <el-button :loading="intakeSaving" @click="saveFromIntake(false)">
            仅存为草稿
          </el-button>
          <el-button type="primary" :loading="intakeSaving" @click="saveFromIntake(true)">
            保存并确认画像
          </el-button>
        </template>
      </template>
    </el-dialog>

    <!-- 新建 / 编辑与确认弹窗（纯 JSON，不含文件上传与敏感字段） -->
    <el-dialog
      v-model="editorVisible"
      :title="editingId === null ? '新建主体档案' : '编辑并确认主体画像'"
      width="720px"
      :close-on-click-modal="false"
      destroy-on-close
    >
      <el-alert
        :type="editorForm.subject_type === 'research_team' ? 'warning' : 'info'"
        show-icon
        :closable="false"
        :title="
          editorForm.subject_type === 'research_team'
            ? '仅填写公开学术与团队信息，严禁输入手机号、邮箱、出生日期、身份证号、住址或财务/合同原件。'
            : '仅采集地区、行业、政策类型、关键词、企业规模与已有资质；确认画像需填写所在地区与所属行业。'
        "
        class="dialog-alert"
      />
      <el-form label-position="top">
        <el-form-item label="主体类型">
          <el-radio-group v-model="editorForm.subject_type" size="small">
            <el-radio-button value="enterprise">企业</el-radio-button>
            <el-radio-button value="research_team">高校科研团队</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <div class="two-col">
          <el-form-item :label="editorForm.subject_type === 'research_team' ? '科研团队 / 机构名称' : '企业名称'" required>
            <el-input v-model="editorForm.name" maxlength="256" :placeholder="editorForm.subject_type === 'research_team' ? '请输入团队或科研机构名称' : '请输入企业名称'" />
          </el-form-item>
          <el-form-item v-if="editorForm.subject_type !== 'research_team'" label="企业规模（可选）">
            <el-select v-model="editorForm.scale" clearable placeholder="请选择规模" style="width: 100%">
              <el-option v-for="s in facets.scales" :key="s" :label="s" :value="s" />
            </el-select>
          </el-form-item>
          <el-form-item v-else label="依托高校 / 科研机构（公开）">
            <el-input v-model="editorForm.research_meta.institution" maxlength="256" placeholder="例如：北京交通大学工业互联网安全研究中心" />
          </el-form-item>
        </div>
        <div v-if="editorForm.subject_type === 'research_team'" class="two-col">
          <el-form-item label="带头人姓名（公开，可选）">
            <el-input v-model="editorForm.research_meta.leader_name" maxlength="64" placeholder="例如：陶耀东" />
          </el-form-item>
          <el-form-item label="带头人职称/职务（公开，可选）">
            <el-input v-model="editorForm.research_meta.leader_title" maxlength="128" placeholder="例如：教授 / 研究员" />
          </el-form-item>
        </div>
        <div class="two-col">
          <el-form-item label="所在地区（确认时必填）" required>
            <el-select v-model="editorForm.region_code" clearable filterable placeholder="请选择地区" style="width: 100%">
              <el-option v-for="r in facets.regions" :key="r.code" :label="r.name" :value="r.code" />
            </el-select>
          </el-form-item>
          <el-form-item :label="editorForm.subject_type === 'research_team' ? '所属学科/领域（科研团队可默认科学研究）' : '所属行业（确认时必填）'" :required="editorForm.subject_type !== 'research_team'">
            <el-select v-model="editorForm.industry_code" clearable filterable placeholder="请选择标准行业" style="width: 100%">
              <el-option v-for="i in facets.industries" :key="i.code" :label="i.name" :value="i.code" />
            </el-select>
          </el-form-item>
        </div>
        <template v-if="editorForm.subject_type === 'research_team'">
          <el-form-item label="核心研究方向（公开标签，可回车新增）">
            <el-select v-model="editorForm.research_meta.research_fields" multiple clearable filterable allow-create default-first-option placeholder="例如：工业互联网安全、工控安全、工业软件、商用密码" style="width: 100%" />
          </el-form-item>
          <el-form-item label="协同关联地区（跨区域产学研匹配，可选）">
            <el-select v-model="editorForm.research_meta.secondary_regions" multiple clearable filterable placeholder="选择协同落地省市（如辽宁省、沈阳市）" style="width: 100%">
              <el-option v-for="r in facets.regions" :key="r.code" :label="r.name" :value="r.code" />
            </el-select>
          </el-form-item>
          <el-form-item label="产学研协同企业（公开名称，可选）">
            <el-select v-model="editorForm.research_meta.collab_enterprises" multiple clearable filterable allow-create default-first-option placeholder="例如：北京双湃智安科技有限公司" style="width: 100%" />
          </el-form-item>
          <el-form-item label="代表性公开纵向项目（名称/类别摘要，可选）">
            <el-select v-model="editorForm.research_meta.prior_projects" multiple clearable filterable allow-create default-first-option placeholder="输入公开纵向项目名称后回车" style="width: 100%" />
          </el-form-item>
          <div class="two-col">
            <el-form-item label="公开学术/联盟任职（可选）">
              <el-select v-model="editorForm.research_meta.academic_roles" multiple clearable filterable allow-create default-first-option placeholder="输入公开学术兼职后回车" style="width: 100%" />
            </el-form-item>
            <el-form-item label="代表性科技奖励与荣誉（可选）">
              <el-select v-model="editorForm.research_meta.awards" multiple clearable filterable allow-create default-first-option placeholder="输入省部级/国家级奖项后回车" style="width: 100%" />
            </el-form-item>
          </div>
        </template>
        <el-form-item label="关注政策类型（可选）">
          <el-select v-model="editorForm.policy_types" multiple clearable filterable allow-create default-first-option placeholder="选择或输入关注的政策类型" style="width: 100%">
            <el-option v-for="pt in facets.policy_types" :key="pt" :label="pt" :value="pt" />
          </el-select>
        </el-form-item>
        <el-form-item label="已有资质（可选）">
          <el-select v-model="editorForm.qualifications" multiple clearable filterable allow-create default-first-option placeholder="选择或输入已有资质" style="width: 100%">
            <el-option v-for="q in facets.qualifications" :key="q" :label="q" :value="q" />
          </el-select>
        </el-form-item>
        <el-form-item label="核心关键词（可选）">
          <el-select v-model="editorForm.keywords" multiple clearable filterable allow-create default-first-option placeholder="选择或输入核心关键词" style="width: 100%">
            <el-option v-for="kw in facets.keywords" :key="kw" :label="kw" :value="kw" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editorVisible = false">取消</el-button>
        <el-button :loading="editorSaving" @click="submitEditor(false)">保存为草稿</el-button>
        <el-button type="primary" :loading="editorSaving" @click="submitEditor(true)">保存并确认画像</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.enterprises-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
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
  gap: 10px;
  align-items: center;
}

.quota-card,
.list-card {
  border-radius: 12px;
}

.quota-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}

.quota-info {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}

.quota-label {
  font-size: 13px;
  color: var(--txt-sec);
  font-weight: 600;
}

.quota-num {
  font-size: 16px;
  font-weight: 800;
  color: var(--blue);
}

.quota-num.full {
  color: var(--amber);
}

.quota-sub {
  font-size: 12px;
  color: var(--mut);
}

.quota-controls {
  display: flex;
  align-items: center;
  gap: 12px;
}

.quota-bar {
  margin-top: 4px;
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-weight: 700;
  color: var(--navy);
}

.card-sub {
  font-size: 12px;
  font-weight: 400;
  color: var(--mut);
}

.name-cell {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.name-text {
  font-weight: 600;
  color: var(--navy);
}

.table-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.muted-text {
  color: #94a3b8;
  font-size: 12.5px;
}

.disclaimer-bar {
  padding: 10px 14px;
  background: #f8fafc;
  border: 1px solid var(--line);
  border-radius: 10px;
  font-size: 12px;
  color: var(--mut);
  line-height: 1.6;
}

.dialog-alert {
  margin-bottom: 14px;
}

.intake-upload-box {
  width: 100%;
  padding: 12px 14px;
  border: 1px dashed var(--line);
  border-radius: 10px;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.intake-file-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12.5px;
  color: var(--navy);
}

.intake-upload-tip {
  font-size: 12px;
  line-height: 1.5;
  color: var(--mut);
}

.draft-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
  flex-wrap: wrap;
  gap: 8px;
}

.draft-mode {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--navy);
}

.confirm-hint {
  font-size: 12px;
  font-weight: 600;
  color: var(--amber);
}

.draft-attr-row {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 14px;
  padding: 10px 12px;
  background: #f8fafc;
  border: 1px solid #eef2f6;
  border-radius: 8px;
}

.draft-attr-item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: var(--txt-sec);
}

.draft-form {
  margin-top: 8px;
}

.two-col {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.confirm-guide-alert {
  margin-bottom: 12px;
  border-radius: 10px;
}

.confirm-guide-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.updated-time-cell {
  display: inline-block;
  padding-right: 10px;
  white-space: nowrap;
}

@media (max-width: 720px) {
  .two-col {
    grid-template-columns: 1fr;
  }
}
</style>
