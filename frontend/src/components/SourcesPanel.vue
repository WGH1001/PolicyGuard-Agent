<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index'
import { sourceApi } from '@/api'
import type { PolicySourceItem, PolicySourceListResponse } from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import DiscoveryPanel from '@/components/DiscoveryPanel.vue'

const authStore = useAuthStore()
const activeSubView = ref<'ledger' | 'discovery'>('ledger')

const loading = ref(false)
const checkingId = ref<string | null>(null)
const data = ref<PolicySourceListResponse | null>(null)

const levelFilter = ref('')
const statusFilter = ref('')
const keyword = ref('')

const dialogVisible = ref(false)
const saving = ref(false)
const editingId = ref<string | null>(null)

const formName = ref('')
const formPublisher = ref('')
const formUrl = ref('')
const formLevel = ref('provincial')
const formRegionScope = ref('')
const formAccessMode = ref('manual_import')
const formOwner = ref('')
const formFrequency = ref('')
const formNotes = ref('')

const LEVEL_LABELS: Record<string, string> = {
  national: '国家级',
  provincial: '省级',
  municipal: '市级',
  district: '区级',
}

const ACCESS_MODE_LABELS: Record<string, string> = {
  manual_import: '手动导入',
  'manual+html': '手动导入',
  manual: '手动导入',
  official_fetch: '官方抓取',
  offline_package: '离线导入',
  offline: '离线导入',
  online: '在线采集',
}

function accessModeLabel(mode?: string | null): string {
  const raw = (mode || '').trim()
  if (!raw) return '受控接入'
  return ACCESS_MODE_LABELS[raw] || ACCESS_MODE_LABELS[raw.toLowerCase()] || raw
}

const CHECK_LABELS: Record<string, { text: string; type: 'success' | 'warning' | 'danger' | 'info' }> = {
  ok: { text: '连通正常', type: 'success' },
  fake_ip: { text: 'Fake-IP 提示', type: 'warning' },
  unreachable: { text: '源站不可达', type: 'danger' },
  http_error: { text: 'HTTP 异常', type: 'danger' },
  ssrf_blocked: { text: '安全拦截', type: 'danger' },
}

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

async function fetchSources(): Promise<void> {
  loading.value = true
  try {
    data.value = await sourceApi.list({
      level: levelFilter.value || undefined,
      status: statusFilter.value || undefined,
      keyword: keyword.value.trim() || undefined,
    })
  } catch (err) {
    ElMessage.error(extractError(err, '加载官方来源台账失败'))
  } finally {
    loading.value = false
  }
}

function openCreate(): void {
  editingId.value = null
  formName.value = ''
  formPublisher.value = ''
  formUrl.value = ''
  formLevel.value = 'provincial'
  formRegionScope.value = '北京市'
  formAccessMode.value = 'manual_import'
  formOwner.value = ''
  formFrequency.value = '每周'
  formNotes.value = ''
  dialogVisible.value = true
}

function openEdit(row: PolicySourceItem): void {
  editingId.value = row.source_id
  formName.value = row.source_name
  formPublisher.value = row.publisher || ''
  formUrl.value = row.source_url || ''
  formLevel.value = row.level || 'provincial'
  formRegionScope.value = row.region_scope || ''
  formAccessMode.value = row.access_mode || 'manual_import'
  formOwner.value = row.owner || ''
  formFrequency.value = row.update_frequency || ''
  formNotes.value = row.notes || ''
  dialogVisible.value = true
}

async function handleSave(): Promise<void> {
  if (!formName.value.trim()) {
    ElMessage.warning('请填写来源名称')
    return
  }
  saving.value = true
  try {
    const payload = {
      source_name: formName.value.trim(),
      publisher: formPublisher.value.trim() || null,
      source_url: formUrl.value.trim() || null,
      level: formLevel.value,
      region_scope: formRegionScope.value.trim() || null,
      access_mode: formAccessMode.value,
      owner: formOwner.value.trim() || null,
      update_frequency: formFrequency.value.trim() || null,
      notes: formNotes.value.trim() || null,
    }
    if (editingId.value) {
      await sourceApi.update(editingId.value, payload)
      ElMessage.success('来源信息已更新')
    } else {
      await sourceApi.create(payload)
      ElMessage.success('新官方来源已登记')
    }
    dialogVisible.value = false
    await fetchSources()
  } catch (err) {
    ElMessage.error(extractError(err, '保存来源失败'))
  } finally {
    saving.value = false
  }
}

async function toggleStatus(row: PolicySourceItem): Promise<void> {
  const next = row.status === 'disabled' ? 'active' : 'disabled'
  try {
    await sourceApi.update(row.source_id, { status: next })
    ElMessage.success(next === 'active' ? '来源已启用' : '来源已停用')
    await fetchSources()
  } catch (err) {
    ElMessage.error(extractError(err, '切换状态失败'))
  }
}

async function handleCheck(row: PolicySourceItem): Promise<void> {
  checkingId.value = row.source_id
  try {
    const res = await sourceApi.check(row.source_id)
    if (res.ok) {
      ElMessage.success(`连通正常（HTTP ${res.http_status}）`)
    } else {
      ElMessage.warning(res.error || '源站检查未通过，已保留上次成功时间')
    }
    await fetchSources()
  } catch (err) {
    ElMessage.error(extractError(err, '连通性检查失败'))
  } finally {
    checkingId.value = null
  }
}

onMounted(() => {
  void fetchSources()
})
</script>

<template>
  <div class="sources-panel">
    <div class="subview-switch">
      <el-radio-group v-model="activeSubView" size="small">
        <el-radio-button value="ledger">来源台账</el-radio-button>
        <el-radio-button value="discovery">政策巡检与候选池</el-radio-button>
      </el-radio-group>
    </div>

    <DiscoveryPanel v-if="activeSubView === 'discovery'" />

    <template v-else>
    <el-alert
      type="info"
      :closable="false"
      show-icon
      class="panel-alert"
      title="仅允许登记官方政务/受控渠道域名（.gov.cn / .edu.cn / .org.cn / .ac.cn），禁止商业聚合平台与公众号抓取；连通检查失败绝不覆盖上次成功记录。"
    />

    <div v-if="data" class="stat-strip">
      <div class="stat-chip">全部来源 <strong>{{ data.counts.total }}</strong></div>
      <div class="stat-chip ok">启用中 <strong>{{ data.counts.active }}</strong></div>
      <div class="stat-chip muted">已停用 <strong>{{ data.counts.disabled }}</strong></div>
      <div class="stat-chip ok">检查正常 <strong>{{ data.counts.check_ok }}</strong></div>
      <div class="stat-chip warn">待排查 <strong>{{ data.counts.check_alert }}</strong></div>
    </div>

    <div class="toolbar">
      <el-input
        v-model="keyword"
        size="small"
        clearable
        placeholder="搜来源名称 / 发文机关 / 网址 / 负责人"
        style="width: 260px"
        @keyup.enter="fetchSources"
        @clear="fetchSources"
      />
      <el-select v-model="levelFilter" size="small" clearable placeholder="层级" style="width: 110px" @change="fetchSources">
        <el-option label="国家级" value="national" />
        <el-option label="省级" value="provincial" />
        <el-option label="市级" value="municipal" />
        <el-option label="区级" value="district" />
      </el-select>
      <el-select v-model="statusFilter" size="small" clearable placeholder="状态" style="width: 110px" @change="fetchSources">
        <el-option label="启用中" value="active" />
        <el-option label="已停用" value="disabled" />
      </el-select>
      <el-button size="small" @click="fetchSources">刷新</el-button>
      <div class="spacer"></div>
      <el-button v-if="authStore.isAdmin" size="small" type="primary" @click="openCreate">
        登记官方来源
      </el-button>
    </div>

    <el-table v-loading="loading" :data="data?.items || []" size="small" border stripe>
      <el-table-column label="来源名称" min-width="210">
        <template #default="{ row }">
          <div class="src-name-cell">
            <span class="src-name">{{ row.source_name }}</span>
            <a
              v-if="safeExternalUrl(row.source_url)"
              :href="safeExternalUrl(row.source_url)!"
              target="_blank"
              rel="noopener noreferrer"
              class="src-link"
            >
              打开官方网址 ↗
            </a>
            <span v-else class="src-muted">未登记网址</span>
          </div>
        </template>
      </el-table-column>

      <el-table-column label="层级 / 范围" width="140">
        <template #default="{ row }">
          <div>{{ LEVEL_LABELS[row.level || ''] || row.level || '未标注' }}</div>
          <div class="sub-txt">{{ row.region_scope || '—' }}</div>
        </template>
      </el-table-column>

      <el-table-column label="接入方式" width="120">
        <template #default="{ row }">
          <el-tag size="small" effect="plain" type="info">{{ accessModeLabel(row.access_mode) }}</el-tag>
        </template>
      </el-table-column>

      <el-table-column label="关联政策" width="84" align="center">
        <template #default="{ row }">
          <strong>{{ row.policy_count }}</strong>
        </template>
      </el-table-column>

      <el-table-column label="启停" width="86" align="center">
        <template #default="{ row }">
          <el-tag :type="row.status === 'disabled' ? 'info' : 'success'" size="small" effect="plain">
            {{ row.status === 'disabled' ? '已停用' : '启用中' }}
          </el-tag>
        </template>
      </el-table-column>

      <el-table-column label="最近检查状态" min-width="210">
        <template #default="{ row }">
          <div v-if="row.last_check_status" class="check-cell">
            <el-tag :type="CHECK_LABELS[row.last_check_status]?.type || 'info'" size="small" effect="light">
              {{ CHECK_LABELS[row.last_check_status]?.text || row.last_check_status }}
            </el-tag>
            <span v-if="row.last_checked" class="sub-txt">上次成功：{{ row.last_checked }}</span>
            <div v-if="row.last_check_error" class="err-txt">{{ row.last_check_error }}</div>
          </div>
          <span v-else class="src-muted">尚未检查</span>
        </template>
      </el-table-column>

      <el-table-column v-if="authStore.isAdmin" label="操作" width="210" fixed="right">
        <template #default="{ row }">
          <div class="ops-row">
            <el-button
              size="small"
              link
              type="primary"
              :loading="checkingId === row.source_id"
              :disabled="row.status === 'disabled' || !row.source_url"
              @click="handleCheck(row)"
            >
              连通检查
            </el-button>
            <el-button size="small" link type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button
              size="small"
              link
              :type="row.status === 'disabled' ? 'success' : 'warning'"
              @click="toggleStatus(row)"
            >
              {{ row.status === 'disabled' ? '启用' : '停用' }}
            </el-button>
          </div>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog
      v-model="dialogVisible"
      :title="editingId ? '编辑官方来源' : '登记新官方来源'"
      width="520px"
      destroy-on-close
    >
      <el-form label-width="96px">
        <el-form-item label="来源名称" required>
          <el-input v-model="formName" placeholder="如：北京市科委中关村管委会官网" />
        </el-form-item>
        <el-form-item label="官方网址">
          <el-input v-model="formUrl" placeholder="仅限 .gov.cn / .edu.cn / .org.cn / .ac.cn" />
        </el-form-item>
        <el-form-item label="发布机关">
          <el-input v-model="formPublisher" placeholder="可选" />
        </el-form-item>
        <el-form-item label="层级">
          <el-select v-model="formLevel" style="width: 100%">
            <el-option label="国家级" value="national" />
            <el-option label="省级" value="provincial" />
            <el-option label="市级" value="municipal" />
            <el-option label="区级" value="district" />
          </el-select>
        </el-form-item>
        <el-form-item label="地区范围">
          <el-input v-model="formRegionScope" placeholder="如：全国 / 北京市" />
        </el-form-item>
        <el-form-item label="接入方式">
          <el-select v-model="formAccessMode" style="width: 100%">
            <el-option label="手动保底导入" value="manual_import" />
            <el-option label="官方定向采集" value="official_fetch" />
            <el-option label="离线包导入" value="offline_package" />
          </el-select>
        </el-form-item>
        <el-form-item label="责任人">
          <el-input v-model="formOwner" placeholder="可选" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="formNotes" type="textarea" :rows="2" placeholder="可选" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="handleSave">保存</el-button>
      </template>
    </el-dialog>
    </template>
  </div>
</template>

<style scoped>
.sources-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.panel-alert {
  border-radius: 8px;
}

.stat-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.stat-chip {
  font-size: 12.5px;
  color: var(--txt-sec);
  background: #f8fafc;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 5px 10px;
}

.stat-chip.ok strong {
  color: var(--green);
}

.stat-chip.warn strong {
  color: #d97706;
}

.toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.spacer {
  flex: 1;
}

.src-name-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.src-name {
  font-weight: 600;
  color: var(--navy);
}

.src-link {
  font-size: 12px;
  color: var(--blue);
  text-decoration: none;
}

.src-link:hover {
  text-decoration: underline;
}

.src-muted,
.sub-txt {
  font-size: 12px;
  color: var(--mut);
}

.check-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.err-txt {
  font-size: 11.5px;
  color: #b91c1c;
  line-height: 1.4;
}

.ops-row {
  display: flex;
  align-items: center;
  gap: 6px;
}
</style>
