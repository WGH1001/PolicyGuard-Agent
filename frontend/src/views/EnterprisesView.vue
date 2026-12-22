<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { enterpriseApi } from '@/api'
import type {
  AttributeState,
  EnterpriseFacets,
  EnterpriseItem,
  IntakeMode,
  SmartIntakeResponse,
} from '@/api/types'
import { useProfileStore } from '@/stores/profile'
import ProfileCard from '@/components/ProfileCard.vue'

const route = useRoute()
const router = useRouter()
const profileStore = useProfileStore()

const loading = ref(false)
const loadError = ref('')
const includeArchived = ref(false)
const items = ref<EnterpriseItem[]>([])
const usedCount = ref(0)
const archivedCount = ref(0)
const confirmedGuideName = ref<string | null>(null)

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
// 智能建档（纯 JSON 双轨抽取 → 人工核对 → 保存/确认）
// ---------------------------------------------------------------------------
const intakeVisible = ref(false)
const intakeLoading = ref(false)
const intakeSaving = ref(false)
const intakeForm = reactive({
  name: '',
  intro: '',
})
const intakeUsedIntro = ref(false)
const intakeResult = ref<SmartIntakeResponse | null>(null)
const intakeSourceNotice = computed(() => {
  if (!intakeResult.value) return ''
  if (intakeUsedIntro.value) {
    return '数据来源：基于用户粘贴的公开简介 / 官网摘要抽取，请人工核对后确认入库。'
  }
  if (intakeResult.value.provenance?.source === 'tenant_enterprise') {
    return '数据来源：命中本租户已有企业档案草稿，请核对最新信息后确认。'
  }
  return '数据来源：未提供公开简介，仅按企业名称推断（建议补充官网公开简介或人工核对）。'
})
const draftEdit = reactive({
  name: '',
  region_code: '' as string | null,
  industry_code: '' as string | null,
  scale: '' as string | null,
  policy_types: [] as string[],
  qualifications: [] as string[],
  keywords: [] as string[],
  activateAfterSave: true,
})

function openSmartIntake(prefillName?: unknown): void {
  intakeForm.name = typeof prefillName === 'string' ? prefillName : ''
  intakeForm.intro = ''
  intakeUsedIntro.value = false
  intakeResult.value = null
  intakeVisible.value = true
}

async function runSmartIntake(): Promise<void> {
  const cleanName = intakeForm.name.trim()
  if (!cleanName) {
    ElMessage.warning('请先输入企业名称')
    return
  }
  const cleanIntro = intakeForm.intro.trim()
  const usedIntro = Boolean(cleanIntro)
  intakeLoading.value = true
  try {
    const res = await enterpriseApi.smartIntake({
      name: cleanName,
      intro: cleanIntro || null,
    })
    intakeUsedIntro.value = usedIntro
    intakeResult.value = res
    draftEdit.name = res.draft.name
    draftEdit.region_code = res.draft.region_code || ''
    draftEdit.industry_code = res.draft.industry_code || ''
    draftEdit.scale = res.draft.scale || ''
    draftEdit.policy_types = [...(res.draft.policy_types || [])]
    draftEdit.qualifications = [...(res.draft.qualifications || [])]
    draftEdit.keywords = [...(res.draft.keywords || [])]
    draftEdit.activateAfterSave = !activeItem.value
  } catch (err) {
    ElMessage.error(extractErrorMessage(err, '智能建档解析失败'))
  } finally {
    intakeLoading.value = false
  }
}

async function saveFromIntake(confirmNow: boolean): Promise<void> {
  const cleanName = draftEdit.name.trim()
  if (!cleanName) {
    ElMessage.warning('企业名称不能为空')
    return
  }
  if (confirmNow && (!draftEdit.region_code || !draftEdit.industry_code)) {
    ElMessage.warning('确认画像时必须选择所在地区与所属行业')
    return
  }
  intakeSaving.value = true
  try {
    const created = await enterpriseApi.create({
      name: cleanName,
      region_code: draftEdit.region_code || null,
      industry_code: draftEdit.industry_code || null,
      scale: draftEdit.scale || null,
      policy_types: draftEdit.policy_types,
      qualifications: draftEdit.qualifications,
      keywords: draftEdit.keywords,
    })
    let latest = created
    if (confirmNow) {
      latest = await enterpriseApi.confirmProfile(created.id, {
        region_code: draftEdit.region_code as string,
        industry_code: draftEdit.industry_code as string,
        scale: draftEdit.scale || null,
        policy_types: draftEdit.policy_types,
        qualifications: draftEdit.qualifications,
        keywords: draftEdit.keywords,
      })
    }
    if (draftEdit.activateAfterSave) {
      latest = await enterpriseApi.activate(created.id)
      profileStore.setActive(latest)
    }
    intakeVisible.value = false
    if (confirmNow) {
      confirmedGuideName.value = cleanName
    }
    ElMessage.success(confirmNow ? '企业画像已保存并确认' : '企业草稿已保存，请稍后人工确认画像')
    await fetchList()
  } catch (err) {
    ElMessage.error(extractErrorMessage(err, '保存企业档案失败'))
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
  name: '',
  region_code: '' as string,
  industry_code: '' as string,
  scale: '' as string,
  policy_types: [] as string[],
  qualifications: [] as string[],
  keywords: [] as string[],
})

function openCreateDialog(): void {
  editingId.value = null
  editorForm.name = ''
  editorForm.region_code = ''
  editorForm.industry_code = ''
  editorForm.scale = ''
  editorForm.policy_types = []
  editorForm.qualifications = []
  editorForm.keywords = []
  editorVisible.value = true
}

function openEditDialog(row: EnterpriseItem): void {
  editingId.value = row.id
  editorForm.name = row.name
  editorForm.region_code = row.region_code || ''
  editorForm.industry_code = row.industry_code || ''
  editorForm.scale = row.scale || ''
  editorForm.policy_types = [...(row.policy_types || [])]
  editorForm.qualifications = [...(row.qualifications || [])]
  editorForm.keywords = [...(row.keywords || [])]
  editorVisible.value = true
}

async function submitEditor(confirmNow: boolean): Promise<void> {
  const cleanName = editorForm.name.trim()
  if (!cleanName) {
    ElMessage.warning('请填写企业名称')
    return
  }
  if (confirmNow && (!editorForm.region_code || !editorForm.industry_code)) {
    ElMessage.warning('确认画像时必须选择所在地区与所属行业')
    return
  }
  editorSaving.value = true
  try {
    let targetId = editingId.value
    if (targetId === null) {
      const created = await enterpriseApi.create({
        name: cleanName,
        region_code: editorForm.region_code || null,
        industry_code: editorForm.industry_code || null,
        scale: editorForm.scale || null,
        policy_types: editorForm.policy_types,
        qualifications: editorForm.qualifications,
        keywords: editorForm.keywords,
      })
      targetId = created.id
    } else {
      await enterpriseApi.update(targetId, {
        name: cleanName,
        region_code: editorForm.region_code || null,
        industry_code: editorForm.industry_code || null,
        scale: editorForm.scale || null,
        policy_types: editorForm.policy_types,
        qualifications: editorForm.qualifications,
        keywords: editorForm.keywords,
      })
    }
    if (confirmNow && targetId !== null) {
      await enterpriseApi.confirmProfile(targetId, {
        region_code: editorForm.region_code,
        industry_code: editorForm.industry_code,
        scale: editorForm.scale || null,
        policy_types: editorForm.policy_types,
        qualifications: editorForm.qualifications,
        keywords: editorForm.keywords,
      })
    }
    editorVisible.value = false
    if (confirmNow) {
      confirmedGuideName.value = cleanName
    }
    ElMessage.success(confirmNow ? '画像已保存并确认' : '企业档案已保存')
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
        <h2>企业画像</h2>
        <p>一次建档、长期跟踪。同一租户按需维护多份企业档案，同时仅激活 1 个用于后续政策匹配。</p>
      </div>

      <div class="head-actions">
        <el-button type="primary" @click="openSmartIntake()">
          智能建档
        </el-button>
        <el-button @click="openCreateDialog">
          新建企业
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
          <span>「{{ confirmedGuideName }}」企业画像已确认完成，可立即查看匹配的政策清单。</span>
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
      @edit="openEditDialog"
      @activate="handleActivate"
      @archive="handleArchive"
    />

    <!-- 企业列表 -->
    <el-card shadow="never" class="list-card">
      <template #header>
        <div class="card-head">
          <span>企业档案列表</span>
          <span class="card-sub">仅展示当前租户数据，跨租户完全隔离</span>
        </div>
      </template>

      <div v-loading="loading">
        <el-empty
          v-if="!loading && !loadError && items.length === 0"
          description="当前租户尚未建立任何企业档案，可点击「智能建档」快速录入。"
        >
          <el-button type="primary" @click="openSmartIntake()">立即智能建档</el-button>
        </el-empty>

        <el-table v-else :data="items" stripe style="width: 100%">
          <el-table-column label="企业名称" min-width="210">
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

          <el-table-column label="地区" min-width="120">
            <template #default="{ row }">{{ row.region_name || '待补充' }}</template>
          </el-table-column>

          <el-table-column label="行业" min-width="170">
            <template #default="{ row }">{{ row.industry_name || '待补充' }}</template>
          </el-table-column>

          <el-table-column label="规模" width="105">
            <template #default="{ row }">{{ row.scale || '待补充' }}</template>
          </el-table-column>

          <el-table-column label="已有资质" min-width="190">
            <template #default="{ row }">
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

          <el-table-column label="更新时间" width="150">
            <template #default="{ row }">{{ formatTime(row.updated_at) }}</template>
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

    <!-- 智能建档弹窗（纯 JSON，无文件上传） -->
    <el-dialog
      v-model="intakeVisible"
      title="智能建档（轻量画像草稿）"
      width="720px"
      :close-on-click-modal="false"
      destroy-on-close
    >
      <el-alert
        type="warning"
        show-icon
        :closable="false"
        title="隐私边界：请仅填写企业名称与公开简介，严禁输入财务报表、工资社保、员工明细、身份证/银行账号或申报材料原件。"
        class="dialog-alert"
      />

      <el-form label-position="top">
        <el-form-item label="企业名称（必填）" required>
          <el-input
            v-model="intakeForm.name"
            maxlength="256"
            placeholder="例如：北京双湃智安"
            clearable
            @keyup.enter="runSmartIntake"
          />
        </el-form-item>
        <el-form-item label="公开简介 / 官网摘要（可选）">
          <el-input
            v-model="intakeForm.intro"
            type="textarea"
            :rows="3"
            placeholder="可粘贴官网公开简介，用于辅助识别地区、行业、资质与关键词"
          />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="intakeLoading" @click="runSmartIntake">
            生成画像草稿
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
          <div class="two-col">
            <el-form-item label="企业名称">
              <el-input v-model="draftEdit.name" maxlength="256" />
            </el-form-item>
            <el-form-item label="企业规模（可选）">
              <el-select v-model="draftEdit.scale" clearable placeholder="待补充" style="width: 100%">
                <el-option v-for="s in facets.scales" :key="s" :label="s" :value="s" />
              </el-select>
            </el-form-item>
          </div>
          <div class="two-col">
            <el-form-item label="所在地区（确认时必填）" required>
              <el-select v-model="draftEdit.region_code" clearable filterable placeholder="请选择地区" style="width: 100%">
                <el-option v-for="r in facets.regions" :key="r.code" :label="r.name" :value="r.code" />
              </el-select>
            </el-form-item>
            <el-form-item label="所属行业（确认时必填）" required>
              <el-select v-model="draftEdit.industry_code" clearable filterable placeholder="请选择标准行业" style="width: 100%">
                <el-option v-for="i in facets.industries" :key="i.code" :label="i.name" :value="i.code" />
              </el-select>
            </el-form-item>
          </div>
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
      :title="editingId === null ? '新建企业档案' : '编辑并确认企业画像'"
      width="680px"
      :close-on-click-modal="false"
      destroy-on-close
    >
      <el-alert
        type="info"
        show-icon
        :closable="false"
        title="仅采集地区、行业、政策类型、关键词、企业规模与已有资质；确认画像需填写所在地区与所属行业。"
        class="dialog-alert"
      />
      <el-form label-position="top">
        <div class="two-col">
          <el-form-item label="企业名称" required>
            <el-input v-model="editorForm.name" maxlength="256" placeholder="请输入企业名称" />
          </el-form-item>
          <el-form-item label="企业规模（可选）">
            <el-select v-model="editorForm.scale" clearable placeholder="请选择规模" style="width: 100%">
              <el-option v-for="s in facets.scales" :key="s" :label="s" :value="s" />
            </el-select>
          </el-form-item>
        </div>
        <div class="two-col">
          <el-form-item label="所在地区（确认时必填）" required>
            <el-select v-model="editorForm.region_code" clearable filterable placeholder="请选择地区" style="width: 100%">
              <el-option v-for="r in facets.regions" :key="r.code" :label="r.name" :value="r.code" />
            </el-select>
          </el-form-item>
          <el-form-item label="所属行业（确认时必填）" required>
            <el-select v-model="editorForm.industry_code" clearable filterable placeholder="请选择标准行业" style="width: 100%">
              <el-option v-for="i in facets.industries" :key="i.code" :label="i.name" :value="i.code" />
            </el-select>
          </el-form-item>
        </div>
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

@media (max-width: 720px) {
  .two-col {
    grid-template-columns: 1fr;
  }
}
</style>
