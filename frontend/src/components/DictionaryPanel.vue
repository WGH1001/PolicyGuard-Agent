<script setup lang="ts">
import { onMounted, reactive, ref, watch } from 'vue'
import { dictionaryApi } from '@/api'
import { cleanPolicyTitle } from '@/utils/policyTitle'
import type {
  CoreDictionaryDetailOut,
  CoreDictionaryKind,
  DictionaryItem,
  DictionarySummary,
  DictionaryType,
} from '@/api/types'

const summary = ref<DictionarySummary>({
  regions: 0,
  industries: 0,
  policy_types: 0,
  application_windows: 0,
})
const summaryLoading = ref(false)
const activeCoreKind = ref<CoreDictionaryKind | null>(null)
const coreDetailLoading = ref(false)
const coreDetail = ref<CoreDictionaryDetailOut | null>(null)

const CORE_CARDS: Array<{ kind: CoreDictionaryKind; label: string; countKey: keyof DictionarySummary }> = [
  { kind: 'regions', label: '地区字典', countKey: 'regions' },
  { kind: 'industries', label: '可选行业字典', countKey: 'industries' },
  { kind: 'policy_types', label: '政策类型标准值', countKey: 'policy_types' },
  { kind: 'application_windows', label: '申报窗口记录', countKey: 'application_windows' },
]

const REGION_LEVEL_LABELS: Record<string, string> = {
  national: '国家级',
  provincial: '省级/直辖市',
  municipal: '地级市',
  district: '区县',
}

const POLICY_STATUS_LABELS: Record<string, string> = {
  active: '现行有效',
  closed: '已关闭',
  expired: '已过期',
  superseded: '已被替代',
  revoked: '已废止',
}

async function toggleCoreDetail(kind: CoreDictionaryKind): Promise<void> {
  if (activeCoreKind.value === kind) {
    activeCoreKind.value = null
    coreDetail.value = null
    return
  }
  activeCoreKind.value = kind
  coreDetailLoading.value = true
  try {
    coreDetail.value = await dictionaryApi.coreDetail(kind)
  } catch (err: unknown) {
    ElMessage.error(extractError(err, '读取核心字典明细失败'))
    coreDetail.value = null
  } finally {
    coreDetailLoading.value = false
  }
}

const activeType = ref<DictionaryType>('department')
const includeDisabled = ref(true)
const loading = ref(false)
const items = ref<DictionaryItem[]>([])

const dialogVisible = ref(false)
const saving = ref(false)
const editingItem = ref<DictionaryItem | null>(null)
const form = reactive<{
  code: string
  label: string
  description: string
  sort_order: number
}>({
  code: '',
  label: '',
  description: '',
  sort_order: 0,
})

const TYPE_OPTIONS: Array<{ key: DictionaryType; label: string; desc: string }> = [
  { key: 'feature_category', label: '功能分类字典', desc: '管理平台业务功能标签与菜单分组口径' },
  { key: 'department', label: '部门分组字典', desc: '用于用户账号归属的租户内业务部门分组' },
  { key: 'position', label: '职位分组字典', desc: '用于用户账号归属的岗位/职位标签' },
]

function extractError(err: unknown, fallback: string): string {
  const axiosErr = err as { response?: { data?: { detail?: unknown } }; message?: string }
  const detail = axiosErr?.response?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail.trim()
  if (detail && typeof detail === 'object' && 'message' in detail) {
    const msg = (detail as { message?: unknown }).message
    if (typeof msg === 'string' && msg.trim()) return msg.trim()
  }
  return axiosErr?.message || fallback
}

async function loadSummary(): Promise<void> {
  summaryLoading.value = true
  try {
    summary.value = await dictionaryApi.summary()
  } catch (err: unknown) {
    ElMessage.error(extractError(err, '读取核心字典统计失败'))
  } finally {
    summaryLoading.value = false
  }
}

async function loadItems(): Promise<void> {
  loading.value = true
  try {
    items.value = await dictionaryApi.list({
      dict_type: activeType.value,
      include_disabled: includeDisabled.value,
    })
  } catch (err: unknown) {
    ElMessage.error(extractError(err, '读取字典列表失败'))
  } finally {
    loading.value = false
  }
}

function openCreate(): void {
  editingItem.value = null
  form.code = ''
  form.label = ''
  form.description = ''
  form.sort_order = 0
  dialogVisible.value = true
}

function openEdit(row: DictionaryItem): void {
  editingItem.value = row
  form.code = row.code
  form.label = row.label
  form.description = row.description || ''
  form.sort_order = row.sort_order
  dialogVisible.value = true
}

async function submitForm(): Promise<void> {
  const label = form.label.trim()
  if (!label) {
    ElMessage.warning('请填写字典名称')
    return
  }
  saving.value = true
  try {
    if (editingItem.value) {
      await dictionaryApi.update(editingItem.value.dict_id, {
        label,
        description: form.description.trim() || null,
        sort_order: form.sort_order,
      })
      ElMessage.success('字典项已更新')
    } else {
      const code = form.code.trim()
      if (!/^[A-Za-z0-9_-]{1,32}$/.test(code)) {
        ElMessage.warning('编码仅允许 1~32 位字母、数字、下划线或短横线')
        saving.value = false
        return
      }
      await dictionaryApi.create({
        dict_type: activeType.value,
        code,
        label,
        description: form.description.trim() || null,
        sort_order: form.sort_order,
      })
      ElMessage.success('字典项已新增')
    }
    dialogVisible.value = false
    await loadItems()
  } catch (err: unknown) {
    ElMessage.error(extractError(err, '保存字典项失败'))
  } finally {
    saving.value = false
  }
}

async function handleToggle(row: DictionaryItem): Promise<void> {
  try {
    const updated = await dictionaryApi.toggle(row.dict_id)
    ElMessage.success(`「${updated.label}」已${updated.enabled ? '启用' : '停用'}`)
    await loadItems()
  } catch (err: unknown) {
    ElMessage.error(extractError(err, '切换状态失败'))
  }
}

watch([activeType, includeDisabled], () => {
  void loadItems()
})

onMounted(() => {
  void loadSummary()
  void loadItems()
})
</script>

<template>
  <div class="dict-panel">
    <section class="summary-section" v-loading="summaryLoading">
      <div class="section-head">
        <div>
          <h3>核心业务只读字典（实时统计）</h3>
          <p>源自全球共享政策库字典表，随数据导入实时刷新。</p>
        </div>
      </div>
      <div class="summary-grid">
        <button
          v-for="card in CORE_CARDS"
          :key="card.kind"
          type="button"
          class="summary-card"
          :class="{ active: activeCoreKind === card.kind }"
          @click="toggleCoreDetail(card.kind)"
        >
          <div class="summary-top">
            <span class="summary-label">{{ card.label }}</span>
            <span class="summary-hint">{{ activeCoreKind === card.kind ? '收起明细' : '点击查看明细' }}</span>
          </div>
          <div class="summary-value">{{ summary[card.countKey] }} 项</div>
        </button>
      </div>

      <div v-if="activeCoreKind" v-loading="coreDetailLoading" class="core-detail-box">
        <div class="core-detail-head">
          <strong>{{ coreDetail?.label || '内置只读明细' }}（共 {{ coreDetail?.total ?? 0 }} 条）</strong>
          <el-button link size="small" @click="toggleCoreDetail(activeCoreKind)">收起</el-button>
        </div>

        <el-table
          v-if="coreDetail?.kind === 'regions'"
          :data="coreDetail.items"
          border
          stripe
          size="small"
          max-height="280"
        >
          <el-table-column prop="code" label="地区编码" width="120" />
          <el-table-column prop="name" label="地区名称" min-width="160" />
          <el-table-column label="层级" width="120">
            <template #default="{ row }">{{ REGION_LEVEL_LABELS[String(row.level || '')] || row.level || '—' }}</template>
          </el-table-column>
          <el-table-column label="上级编码" width="120">
            <template #default="{ row }">{{ row.parent_code || '—' }}</template>
          </el-table-column>
        </el-table>

        <el-table
          v-else-if="coreDetail?.kind === 'industries'"
          :data="coreDetail.items"
          border
          stripe
          size="small"
          max-height="280"
        >
          <el-table-column prop="code" label="行业编码" width="110" />
          <el-table-column prop="name" label="行业名称" width="220" />
          <el-table-column label="上级编码" width="100">
            <template #default="{ row }">{{ row.parent_code || '—' }}</template>
          </el-table-column>
          <el-table-column label="别名关键词" min-width="220" show-overflow-tooltip>
            <template #default="{ row }">{{ row.aliases || '—' }}</template>
          </el-table-column>
        </el-table>

        <el-table
          v-else-if="coreDetail?.kind === 'policy_types'"
          :data="coreDetail.items"
          border
          stripe
          size="small"
          max-height="280"
        >
          <el-table-column prop="code" label="标准名称" width="180" />
          <el-table-column label="关联政策数量" width="140" align="center">
            <template #default="{ row }">{{ row.policy_count ?? 0 }} 篇</template>
          </el-table-column>
        </el-table>

        <el-table
          v-else-if="coreDetail?.kind === 'application_windows'"
          :data="coreDetail.items"
          border
          stripe
          size="small"
          max-height="280"
        >
          <el-table-column label="所属政策" min-width="240" show-overflow-tooltip>
            <template #default="{ row }">{{ cleanPolicyTitle(row.policy_title) || '—' }}</template>
          </el-table-column>
          <el-table-column label="批次" width="110">
            <template #default="{ row }">{{ row.batch_no || '常规批次' }}</template>
          </el-table-column>
          <el-table-column label="开放日期" width="120">
            <template #default="{ row }">{{ row.open_at || '—' }}</template>
          </el-table-column>
          <el-table-column label="截止日期" width="120">
            <template #default="{ row }">{{ row.close_at || '常年/未定' }}</template>
          </el-table-column>
          <el-table-column label="政策状态" width="100" align="center">
            <template #default="{ row }">{{ POLICY_STATUS_LABELS[String(row.policy_status || '')] || row.policy_status || '—' }}</template>
          </el-table-column>
        </el-table>
      </div>
    </section>

    <section class="manage-section">
      <div class="manage-head">
        <el-radio-group v-model="activeType">
          <el-radio-button v-for="opt in TYPE_OPTIONS" :key="opt.key" :value="opt.key">
            {{ opt.label }}
          </el-radio-button>
        </el-radio-group>

        <div class="manage-actions">
          <el-switch v-model="includeDisabled" active-text="含已停用" />
          <el-button type="primary" @click="openCreate">新增字典项</el-button>
        </div>
      </div>

      <p class="type-desc">
        部门分组字典用于账号所属业务部门与职位分组管理 · 当前分类：{{ TYPE_OPTIONS.find((t) => t.key === activeType)?.desc }}
      </p>

      <el-table v-loading="loading" :data="items" border stripe size="small" style="width: 100%">
        <el-table-column prop="code" label="编码" width="150" />
        <el-table-column prop="label" label="名称" width="160" />
        <el-table-column prop="description" label="说明" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">{{ row.description || '—' }}</template>
        </el-table-column>
        <el-table-column prop="sort_order" label="排序" width="80" align="center" />
        <el-table-column label="状态" width="90" align="center">
          <template #default="{ row }">
            <el-tag :type="row.enabled ? 'success' : 'info'" size="small" effect="light">
              {{ row.enabled ? '启用' : '已停用' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="150" align="center">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openEdit(row)">编辑</el-button>
            <el-button link :type="row.enabled ? 'danger' : 'success'" size="small" @click="handleToggle(row)">
              {{ row.enabled ? '停用' : '启用' }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </section>

    <el-dialog
      v-model="dialogVisible"
      :title="editingItem ? '编辑字典项' : '新增字典项'"
      width="440px"
      destroy-on-close
    >
      <el-form label-width="88px">
        <el-form-item label="编码" required>
          <el-input
            v-model="form.code"
            :disabled="Boolean(editingItem)"
            placeholder="字母/数字/下划线/短横线"
            maxlength="32"
          />
        </el-form-item>
        <el-form-item label="名称" required>
          <el-input v-model="form.label" placeholder="请输入中文显示名称" maxlength="64" />
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="form.description" type="textarea" :rows="2" maxlength="256" />
        </el-form-item>
        <el-form-item label="排序权重">
          <el-input-number v-model="form.sort_order" :min="-999" :max="9999" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submitForm">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.dict-panel {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.section-head h3 {
  margin: 0;
  font-size: 15px;
  color: var(--navy);
}

.section-head p {
  margin: 4px 0 12px;
  font-size: 12.5px;
  color: var(--mut);
}

.summary-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

.summary-card {
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 14px 16px;
  background: var(--card);
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s, background 0.15s;
}

.summary-card:hover,
.summary-card.active {
  border-color: var(--blue);
  background: var(--blue-soft);
  box-shadow: var(--shadow-sm);
}

.summary-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.summary-label {
  font-size: 12px;
  color: var(--mut);
}

.summary-hint {
  font-size: 11px;
  color: var(--blue);
  font-weight: 600;
}

.summary-value {
  margin-top: 6px;
  font-size: 20px;
  font-weight: 800;
  color: var(--navy);
}

.core-detail-box {
  margin-top: 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 12px 14px;
  background: var(--card);
}

.core-detail-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
  font-size: 13px;
  color: var(--navy);
}

.manage-section {
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 16px 18px;
  background: var(--card);
}

.manage-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.manage-actions {
  display: flex;
  align-items: center;
  gap: 12px;
}

.type-desc {
  margin: 10px 0 14px;
  font-size: 12.5px;
  color: var(--mut);
}

@media (max-width: 960px) {
  .summary-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
