<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { calendarApi } from '@/api'
import type {
  CalendarListResponse,
  CalendarObligationItem,
  CalendarObligationType,
  CalendarRemindLevel,
  CalendarStatus,
} from '@/api/types'
import { cleanPolicyTitle } from '@/utils/policyTitle'

const router = useRouter()

function todayIso(): string {
  const now = new Date()
  const y = now.getFullYear()
  const m = String(now.getMonth() + 1).padStart(2, '0')
  const d = String(now.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

function currentMonthIso(): string {
  return todayIso().slice(0, 7)
}

const loading = ref(false)
const syncing = ref(false)
const errorCode = ref('')
const errorMessage = ref('')

const viewMode = ref<'list' | 'month'>('list')
const asOf = ref(todayIso())
const activeMonth = ref(currentMonthIso())
const filterMonthEnabled = ref(false)
const typeFilter = ref<'' | CalendarObligationType>('')
const remindFilter = ref<'' | CalendarRemindLevel>('')
const statusFilter = ref<'' | CalendarStatus>('')

const data = ref<CalendarListResponse | null>(null)

const editVisible = ref(false)
const savingEdit = ref(false)
const editRow = ref<CalendarObligationItem | null>(null)
const editDueAt = ref<string | null>(null)
const editNote = ref('')

const PHASE_LABELS: Record<string, string> = {
  not_open: '未开放',
  open: '受理/开放中',
  closed: '已截止/关闭',
}

const STATUS_LABELS: Record<CalendarStatus, string> = {
  pending: '待办',
  done: '已处理',
  snoozed: '已延后',
}

const WEEKDAYS = ['一', '二', '三', '四', '五', '六', '日']

const alertCards = computed(() => {
  const c = data.value?.counts
  return [
    { key: 'overdue' as const, label: '已逾期/已截止', count: c?.overdue ?? 0, tone: 'danger' },
    { key: 'T-1' as const, label: 'T-1（1 天内）', count: c?.['T-1'] ?? 0, tone: 'danger' },
    { key: 'T-3' as const, label: 'T-3（3 天内）', count: c?.['T-3'] ?? 0, tone: 'warning' },
    { key: 'T-7' as const, label: 'T-7（7 天内）', count: c?.['T-7'] ?? 0, tone: 'warning' },
    { key: 'T-30' as const, label: 'T-30（30 天内）', count: c?.['T-30'] ?? 0, tone: 'info' },
  ]
})

const noDueItems = computed(() =>
  (data.value?.items || []).filter((it) => !it.due_at),
)

const monthCells = computed(() => {
  const [yStr, mStr] = (activeMonth.value || currentMonthIso()).split('-')
  const year = Number(yStr)
  const monthIdx = Number(mStr) - 1
  if (!Number.isFinite(year) || !Number.isFinite(monthIdx)) return []

  const first = new Date(year, monthIdx, 1)
  const daysInMonth = new Date(year, monthIdx + 1, 0).getDate()
  // 周一=0 ... 周日=6
  const lead = (first.getDay() + 6) % 7
  const byDate: Record<string, CalendarObligationItem[]> = {}
  for (const it of data.value?.items || []) {
    if (it.due_at && it.due_at.startsWith(activeMonth.value)) {
      if (!byDate[it.due_at]) byDate[it.due_at] = []
      byDate[it.due_at].push(it)
    }
  }

  const cells: Array<{ key: string; day: number | null; iso: string; items: CalendarObligationItem[] }> = []
  for (let i = 0; i < lead; i++) {
    cells.push({ key: `pad-${i}`, day: null, iso: '', items: [] })
  }
  for (let d = 1; d <= daysInMonth; d++) {
    const iso = `${year}-${String(monthIdx + 1).padStart(2, '0')}-${String(d).padStart(2, '0')}`
    cells.push({ key: iso, day: d, iso, items: byDate[iso] || [] })
  }
  return cells
})

function extractError(err: unknown, fallback: string): { code: string; message: string } {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (detail && typeof detail === 'object') {
    const obj = detail as { code?: string; message?: string }
    return { code: obj.code || '', message: obj.message || fallback }
  }
  if (typeof detail === 'string' && detail.trim()) return { code: '', message: detail }
  return { code: '', message: fallback }
}

function remindTagType(item: CalendarObligationItem): 'danger' | 'warning' | 'info' | 'success' {
  if (item.status === 'done') return 'success'
  if (item.remind_level === 'overdue' || item.remind_level === 'T-1') return 'danger'
  if (item.remind_level === 'T-3' || item.remind_level === 'T-7') return 'warning'
  return 'info'
}

async function fetchCalendar(): Promise<void> {
  loading.value = true
  errorCode.value = ''
  errorMessage.value = ''
  try {
    data.value = await calendarApi.list({
      as_of: asOf.value || undefined,
      month: filterMonthEnabled.value && viewMode.value === 'list' ? activeMonth.value || undefined : undefined,
      obligation_type: typeFilter.value || undefined,
      remind_level: remindFilter.value || undefined,
      status: statusFilter.value || undefined,
    })
  } catch (err) {
    data.value = null
    const parsed = extractError(err, '读取申报日历失败')
    errorCode.value = parsed.code
    errorMessage.value = parsed.message
  } finally {
    loading.value = false
  }
}

async function handleSync(): Promise<void> {
  syncing.value = true
  try {
    const res = await calendarApi.sync({ as_of: asOf.value || undefined })
    ElMessage.success(
      `日历同步完成：新增 ${res.created}、更新 ${res.updated}、无变化 ${res.unchanged}（共 ${res.total} 条）`,
    )
    await fetchCalendar()
  } catch (err) {
    ElMessage.error(extractError(err, '同步日历失败').message)
  } finally {
    syncing.value = false
  }
}

async function updateStatus(row: CalendarObligationItem, target: CalendarStatus): Promise<void> {
  try {
    await calendarApi.updateObligation(row.id, {
      status: target,
      as_of: asOf.value || undefined,
    })
    ElMessage.success(`已标记为「${STATUS_LABELS[target]}」`)
    await fetchCalendar()
  } catch (err) {
    ElMessage.error(extractError(err, '更新状态失败').message)
  }
}

function openEdit(row: CalendarObligationItem): void {
  editRow.value = row
  editDueAt.value = row.due_at
  editNote.value = row.note || ''
  editVisible.value = true
}

async function saveEdit(): Promise<void> {
  if (!editRow.value) return
  savingEdit.value = true
  try {
    await calendarApi.updateObligation(editRow.value.id, {
      due_at: editDueAt.value || null,
      note: editNote.value.trim() || null,
      as_of: asOf.value || undefined,
    })
    editVisible.value = false
    ElMessage.success('已更新日历义务日期与备注')
    await fetchCalendar()
  } catch (err) {
    ElMessage.error(extractError(err, '更新失败').message)
  } finally {
    savingEdit.value = false
  }
}

function toggleRemindCard(key: CalendarRemindLevel): void {
  remindFilter.value = remindFilter.value === key ? '' : key
  void fetchCalendar()
}

function shiftMonth(delta: number): void {
  const [yStr, mStr] = (activeMonth.value || currentMonthIso()).split('-')
  const dt = new Date(Number(yStr), Number(mStr) - 1 + delta, 1)
  activeMonth.value = `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}`
  if (filterMonthEnabled.value && viewMode.value === 'list') {
    void fetchCalendar()
  }
}

onMounted(() => {
  void fetchCalendar()
})
</script>

<template>
  <div class="calendar-page">
    <div class="page-head">
      <div>
        <h2>申报日历与分级提醒</h2>
        <p>确定性 T-30 / T-7 / T-3 / T-1 倒计时预警；明确区分「机会型申报窗口」与「强制性合规义务」，绝不编造假日期。</p>
      </div>
      <div class="head-actions">
        <el-button @click="router.push('/watchlist')">← 关注台账</el-button>
        <el-button
          type="primary"
          :loading="syncing"
          :disabled="errorCode === 'no_active_enterprise' || errorCode === 'profile_not_confirmed'"
          @click="handleSync"
        >
          从关注台账同步日历
        </el-button>
      </div>
    </div>

    <el-card v-if="!loading && errorCode === 'no_active_enterprise'" shadow="never" class="state-card">
      <el-empty description="尚未激活任何主体画像，请先建立并激活主体档案后再查看申报日历。">
        <el-button type="primary" @click="router.push('/enterprises')">前往主体画像</el-button>
      </el-empty>
    </el-card>

    <el-card v-else-if="!loading && errorCode === 'profile_not_confirmed'" shadow="never" class="state-card">
      <el-empty description="当前激活主体画像尚未确认，请先确认画像信息后再同步申报日历。">
        <el-button type="primary" @click="router.push('/enterprises')">前往确认画像</el-button>
      </el-empty>
    </el-card>

    <el-alert
      v-else-if="errorMessage"
      type="error"
      show-icon
      :closable="false"
      :title="errorMessage"
    />

    <template v-else>
      <div v-if="data" class="alert-grid">
        <button
          v-for="card in alertCards"
          :key="card.key"
          type="button"
          class="alert-card"
          :class="[card.tone, { active: remindFilter === card.key }]"
          @click="toggleRemindCard(card.key)"
        >
          <span class="alert-label">{{ card.label }}</span>
          <span class="alert-num">{{ card.count }}</span>
        </button>
      </div>

      <el-card shadow="never" class="filter-card">
        <div class="filter-row">
          <div class="f-item">
            <span class="f-label">基准日</span>
            <el-date-picker
              v-model="asOf"
              type="date"
              value-format="YYYY-MM-DD"
              size="small"
              style="width: 150px"
              :clearable="false"
              @change="fetchCalendar"
            />
          </div>

          <div class="f-item">
            <span class="f-label">事项类型</span>
            <el-select
              v-model="typeFilter"
              size="small"
              clearable
              placeholder="全部类别"
              style="width: 160px"
              @change="fetchCalendar"
            >
              <el-option
                :label="`机会型申报窗口 (${data?.counts.opportunity_window ?? 0})`"
                value="opportunity_window"
              />
              <el-option
                :label="`强制性合规义务 (${data?.counts.mandatory_compliance ?? 0})`"
                value="mandatory_compliance"
              />
            </el-select>
          </div>

          <div class="f-item">
            <span class="f-label">状态</span>
            <el-select
              v-model="statusFilter"
              size="small"
              clearable
              placeholder="全部状态"
              style="width: 120px"
              @change="fetchCalendar"
            >
              <el-option label="待办" value="pending" />
              <el-option label="已延后" value="snoozed" />
              <el-option label="已处理" value="done" />
            </el-select>
          </div>

          <div class="f-item">
            <el-radio-group v-model="viewMode" size="small" @change="fetchCalendar">
              <el-radio-button value="list">倒计时列表</el-radio-button>
              <el-radio-button value="month">月历视图</el-radio-button>
            </el-radio-group>
          </div>

          <div v-if="viewMode === 'month'" class="f-item month-nav">
            <el-button size="small" @click="shiftMonth(-1)">←</el-button>
            <span class="month-label">{{ activeMonth }}</span>
            <el-button size="small" @click="shiftMonth(1)">→</el-button>
          </div>
          <div v-else class="f-item">
            <el-switch
              v-model="filterMonthEnabled"
              size="small"
              active-text="仅看当月"
              @change="fetchCalendar"
            />
          </div>
        </div>
      </el-card>

      <div v-loading="loading">
        <template v-if="viewMode === 'month'">
          <div class="legend-bar">
            <span class="legend-chip opp">机会型申报窗口</span>
            <span class="legend-chip mand">强制性合规义务</span>
            <span class="legend-chip done">已处理（不计入预警）</span>
          </div>

          <div class="month-grid">
            <div v-for="wd in WEEKDAYS" :key="wd" class="wd-head">周{{ wd }}</div>
            <div
              v-for="cell in monthCells"
              :key="cell.key"
              class="day-cell"
              :class="{ 'is-pad': cell.day === null, 'is-today': cell.iso === asOf }"
            >
              <div v-if="cell.day !== null" class="day-num">{{ cell.day }}</div>
              <div v-if="cell.items.length" class="cell-events">
                <router-link
                  v-for="ev in cell.items"
                  :key="ev.id"
                  :to="`/policies/${encodeURIComponent(ev.policy_id)}`"
                  class="event-chip"
                  :class="[
                    ev.status === 'done'
                      ? 'is-done'
                      : ev.obligation_type === 'mandatory_compliance'
                        ? 'is-mand'
                        : 'is-opp',
                  ]"
                  :title="cleanPolicyTitle(ev.title)"
                >
                  {{ cleanPolicyTitle(ev.title) }}
                </router-link>
              </div>
            </div>
          </div>

          <el-card v-if="noDueItems.length" shadow="never" class="no-due-card">
            <template #header>
              <span class="sub-head">无固定截止日的持续合规 / 跟进事项（{{ noDueItems.length }}）</span>
            </template>
            <div class="no-due-list">
              <div v-for="item in noDueItems" :key="item.id" class="no-due-row">
                <el-tag
                  size="small"
                  :type="item.obligation_type === 'mandatory_compliance' ? 'warning' : 'primary'"
                  effect="light"
                >
                  {{ item.obligation_type_label }}
                </el-tag>
                <router-link :to="`/policies/${encodeURIComponent(item.policy_id)}`" class="policy-link">
                  {{ cleanPolicyTitle(item.title) }}
                </router-link>
                <span v-if="item.effective_from" class="muted-meta">施行起始：{{ item.effective_from }}</span>
                <span v-if="item.note" class="muted-meta">{{ item.note }}</span>
              </div>
            </div>
          </el-card>
        </template>

        <template v-else>
          <el-empty
            v-if="!loading && data && data.items.length === 0"
            description="暂无日历义务记录。请先在「关注台账」认领政策，或点击右上角「从关注台账同步日历」。"
          >
            <el-button type="primary" @click="router.push('/watchlist')">前往关注台账</el-button>
          </el-empty>

          <div v-else class="ob-list">
            <el-card
              v-for="item in data?.items || []"
              :key="item.id"
              shadow="never"
              class="ob-card"
              :class="[
                item.status === 'done'
                  ? 'is-done'
                  : item.obligation_type === 'mandatory_compliance'
                    ? 'is-mand'
                    : 'is-opp',
              ]"
            >
              <div class="ob-top">
                <div class="ob-main">
                  <div class="ob-badges">
                    <el-tag
                      size="small"
                      :type="item.obligation_type === 'mandatory_compliance' ? 'warning' : 'primary'"
                      effect="dark"
                    >
                      {{ item.obligation_type_label }}
                    </el-tag>
                    <el-tag v-if="item.sub_type_label" size="small" effect="plain">
                      {{ item.sub_type_label }}
                    </el-tag>
                    <el-tag :type="remindTagType(item)" size="small" effect="light">
                      {{ item.remind_label }}
                    </el-tag>
                    <el-tag v-if="item.window_phase" size="small" type="info" effect="plain">
                      {{ PHASE_LABELS[item.window_phase] || item.window_phase }}
                    </el-tag>
                    <el-tag v-if="item.status !== 'pending'" size="small" :type="item.status === 'done' ? 'success' : 'info'" effect="plain">
                      {{ STATUS_LABELS[item.status] }}
                    </el-tag>
                  </div>
                  <router-link :to="`/policies/${encodeURIComponent(item.policy_id)}`" class="ob-title">
                    {{ cleanPolicyTitle(item.title) }}
                  </router-link>
                  <div class="ob-meta">
                    <span v-if="item.region_name">地区：{{ item.region_name }}</span>
                    <span v-if="item.batch_no">批次：{{ item.batch_no }}</span>
                    <span v-if="item.open_at">开放：{{ item.open_at }}</span>
                    <span>截止：{{ item.due_at || '无固定截止日' }}</span>
                    <span v-if="item.effective_from && !item.due_at">施行起始：{{ item.effective_from }}</span>
                    <span v-if="item.document_no">文号：{{ item.document_no }}</span>
                  </div>
                  <div v-if="item.note" class="ob-note">备注：{{ item.note }}</div>
                </div>

                <div class="ob-actions">
                  <el-button
                    v-if="item.status !== 'done'"
                    size="small"
                    type="success"
                    plain
                    @click="updateStatus(item, 'done')"
                  >
                    已处理
                  </el-button>
                  <el-button
                    v-if="item.status === 'pending'"
                    size="small"
                    plain
                    @click="updateStatus(item, 'snoozed')"
                  >
                    延后
                  </el-button>
                  <el-button
                    v-if="item.status !== 'pending'"
                    size="small"
                    plain
                    @click="updateStatus(item, 'pending')"
                  >
                    恢复待办
                  </el-button>
                  <el-button size="small" link type="primary" @click="openEdit(item)">
                    编辑日期 / 备注
                  </el-button>
                </div>
              </div>
            </el-card>
          </div>
        </template>
      </div>
    </template>

    <el-dialog v-model="editVisible" title="调整日历义务" width="460px" destroy-on-close>
      <el-form label-width="96px">
        <el-form-item label="截止日期">
          <el-date-picker
            v-model="editDueAt"
            type="date"
            value-format="YYYY-MM-DD"
            placeholder="可选，留空表示无固定截止日"
            style="width: 100%"
            clearable
          />
        </el-form-item>
        <el-form-item label="事项备注">
          <el-input v-model="editNote" type="textarea" :rows="3" placeholder="记录内部节点或提醒说明" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="savingEdit" @click="saveEdit">保存</el-button>
      </template>
    </el-dialog>

    <div class="disclaimer-bar">
      说明：倒计时严格基于已登记官方申报窗口与台账目标日期按基准日确定性计算；已处理事项不计入待办红点预警，请以官方最新通知为准。
    </div>
  </div>
</template>

<style scoped>
.calendar-page {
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
  flex-wrap: wrap;
}

.state-card,
.filter-card,
.no-due-card {
  border-radius: 12px;
}

.alert-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
}

.alert-card {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 12px 14px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  cursor: pointer;
  transition: all 0.15s;
}

.alert-card:hover {
  border-color: var(--blue);
}

.alert-card.active {
  border-color: var(--blue);
  background: var(--blue-soft);
}

.alert-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--txt-sec);
}

.alert-num {
  font-size: 22px;
  font-weight: 800;
  color: var(--navy);
}

.alert-card.danger .alert-num {
  color: var(--red);
}

.alert-card.warning .alert-num {
  color: var(--amber);
}

.alert-card.info .alert-num {
  color: var(--blue);
}

.filter-row {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}

.f-item {
  display: flex;
  align-items: center;
  gap: 8px;
}

.f-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--txt-sec);
}

.month-nav {
  margin-left: auto;
}

.month-label {
  min-width: 78px;
  text-align: center;
  font-size: 13.5px;
  font-weight: 700;
  color: var(--navy);
}

.legend-bar {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}

.legend-chip {
  font-size: 12px;
  padding: 3px 10px;
  border-radius: 999px;
}

.legend-chip.opp {
  background: var(--blue-soft);
  color: var(--blue);
}

.legend-chip.mand {
  background: var(--amber-soft);
  color: var(--amber);
}

.legend-chip.done {
  background: var(--el-fill-color-light);
  color: var(--txt-sec);
}

.month-grid {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  border-top: 1px solid var(--line);
  border-left: 1px solid var(--line);
  background: var(--card);
  border-radius: 10px;
  overflow: hidden;
}

.wd-head {
  padding: 8px 6px;
  text-align: center;
  font-size: 12px;
  font-weight: 700;
  color: var(--mut);
  background: var(--el-fill-color-lighter);
  border-right: 1px solid var(--line);
  border-bottom: 1px solid var(--line);
}

.day-cell {
  min-height: 92px;
  padding: 6px;
  border-right: 1px solid var(--line);
  border-bottom: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.day-cell.is-pad {
  background: var(--el-fill-color-lighter);
}

.day-cell.is-today {
  background: var(--blue-soft);
}

.day-num {
  font-size: 12px;
  font-weight: 700;
  color: var(--navy);
}

.cell-events {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.event-chip {
  display: block;
  font-size: 11px;
  padding: 2px 5px;
  border-radius: 4px;
  text-decoration: none;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.event-chip.is-opp {
  background: var(--blue-soft);
  color: var(--blue);
}

.event-chip.is-mand {
  background: var(--amber-soft);
  color: var(--amber);
}

.event-chip.is-done {
  background: var(--el-fill-color-light);
  color: var(--mut);
  text-decoration: line-through;
}

.no-due-card {
  margin-top: 12px;
}

.sub-head {
  font-size: 13.5px;
  font-weight: 700;
  color: var(--navy);
}

.no-due-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.no-due-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 13px;
}

.policy-link {
  color: var(--navy);
  font-weight: 600;
  text-decoration: none;
}

.policy-link:hover {
  color: var(--blue);
  text-decoration: underline;
}

.muted-meta {
  font-size: 12px;
  color: var(--mut);
}

.ob-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.ob-card {
  border-radius: 12px;
  border: 1px solid var(--line);
}

.ob-card.is-opp {
  border-left: 4px solid var(--blue);
}

.ob-card.is-mand {
  border-left: 4px solid var(--amber);
}

.ob-card.is-done {
  background: var(--el-fill-color-lighter);
  border-left: 4px solid var(--mut);
  opacity: 0.85;
}

.ob-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  flex-wrap: wrap;
}

.ob-main {
  flex: 1;
  min-width: 260px;
}

.ob-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 8px;
}

.ob-title {
  font-size: 15px;
  font-weight: 700;
  color: var(--navy);
  text-decoration: none;
}

.ob-title:hover {
  color: var(--blue);
  text-decoration: underline;
}

.ob-meta {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 12.5px;
  color: var(--mut);
}

.ob-note {
  margin-top: 6px;
  font-size: 12.5px;
  color: var(--txt-sec);
}

.ob-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.disclaimer-bar {
  padding: 10px 14px;
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--line);
  border-radius: 10px;
  font-size: 12px;
  color: var(--mut);
}

@media (max-width: 1000px) {
  .alert-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
