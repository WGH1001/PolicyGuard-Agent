<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { ElMessageBox } from 'element-plus/es/components/message-box/index'
import { watchlistApi } from '@/api'
import type {
  WatchlistChangeItem,
  WatchlistHistoryEntry,
  WatchlistItem,
  WatchlistListResponse,
  WatchlistStatus,
} from '@/api/types'
import ClauseDiffDrawer from '@/components/ClauseDiffDrawer.vue'
import { useProfileStore } from '@/stores/profile'
import { cleanPolicyTitle } from '@/utils/policyTitle'

const router = useRouter()
const profileStore = useProfileStore()
const subjectLabel = computed(() =>
  profileStore.activeProfile?.subject_type === 'research_team' ? '科研团队' : '企业',
)

const loading = ref(false)
const errorCode = ref('')
const errorMessage = ref('')
const statusFilter = ref<'' | WatchlistStatus>('')
const keyword = ref('')

const listData = ref<WatchlistListResponse | null>(null)
const changes = ref<WatchlistChangeItem[]>([])

const editVisible = ref(false)
const savingEdit = ref(false)
const editItem = ref<WatchlistItem | null>(null)
const editOwner = ref('')
const editTargetDeadline = ref<string | null>(null)
const editNote = ref('')

const historyVisible = ref(false)
const loadingHistory = ref(false)
const historyItem = ref<WatchlistItem | null>(null)
const historyEntries = ref<WatchlistHistoryEntry[]>([])

const diffOpen = ref(false)
const diffPolicyId = ref('')
const diffCompareTo = ref<string | null>(null)
const diffPolicyTitle = ref('')

const STATUS_LABELS: Record<WatchlistStatus, string> = {
  evaluating: '待评估',
  preparing: '准备中',
  submitted: '已申报',
  completed: '已办结',
  expired: '已失效',
}

const ACTION_LABELS: Record<string, string> = {
  created: '认领加入台账',
  updated: '更新跟进信息',
  status_transition: '状态流转',
}

const statePills = computed(() => {
  const c = listData.value?.counts
  return [
    { key: '' as const, label: '全部关注', count: c?.total ?? 0, tone: 'total' },
    { key: 'evaluating' as const, label: '待评估', count: c?.evaluating ?? 0, tone: 'info' },
    { key: 'preparing' as const, label: '准备中', count: c?.preparing ?? 0, tone: 'primary' },
    { key: 'submitted' as const, label: '已申报', count: c?.submitted ?? 0, tone: 'warning' },
    { key: 'completed' as const, label: '已办结', count: c?.completed ?? 0, tone: 'success' },
    { key: 'expired' as const, label: '已失效', count: c?.expired ?? 0, tone: 'danger' },
  ]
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

function statusTagType(status: WatchlistStatus): 'info' | 'primary' | 'warning' | 'success' | 'danger' {
  if (status === 'preparing') return 'primary'
  if (status === 'submitted') return 'warning'
  if (status === 'completed') return 'success'
  if (status === 'expired') return 'danger'
  return 'info'
}

function policyStatusText(status: string): string {
  if (status === 'active') return '现行有效'
  if (status === 'closed') return '已关闭'
  if (status === 'expired') return '已过期'
  if (status === 'superseded') return '已被替代'
  if (status === 'revoked' || status === 'repealed') return '已废止'
  return status
}

function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null
  const trimmed = url.trim()
  return /^https?:\/\//i.test(trimmed) ? trimmed : null
}

function formatTs(raw: string | null): string {
  if (!raw) return '—'
  return raw.replace('T', ' ').slice(0, 16)
}

function formatChangeSummary(changesObj: Record<string, unknown>): string {
  const parts: string[] = []
  for (const [k, v] of Object.entries(changesObj || {})) {
    if (k === 'acknowledged_version') {
      parts.push('已确认变更提醒')
    } else if (k === 'status' && v && typeof v === 'object') {
      const pair = v as { from?: string; to?: string }
      const fromZh = STATUS_LABELS[(pair.from || '') as WatchlistStatus] || pair.from || '无'
      const toZh = STATUS_LABELS[(pair.to || '') as WatchlistStatus] || pair.to || '无'
      parts.push(`状态：${fromZh} → ${toZh}`)
    } else if (k === 'owner' && v && typeof v === 'object') {
      const pair = v as { from?: string | null; to?: string | null }
      parts.push(`负责人：${pair.from || '未填'} → ${pair.to || '未填'}`)
    } else if (k === 'target_deadline' && v && typeof v === 'object') {
      const pair = v as { from?: string | null; to?: string | null }
      parts.push(`目标截止日：${pair.from || '未设'} → ${pair.to || '未设'}`)
    } else if (k === 'note') {
      parts.push('更新了跟进备注')
    } else if (k === 'policy_status' && typeof v === 'string') {
      parts.push(`政策状态：${policyStatusText(v)}`)
    }
  }
  return parts.join('；')
}

async function fetchAll(): Promise<void> {
  loading.value = true
  errorCode.value = ''
  errorMessage.value = ''
  try {
    const [res, chg] = await Promise.all([
      watchlistApi.list({
        status: statusFilter.value || undefined,
        keyword: keyword.value.trim() || undefined,
      }),
      watchlistApi.changes(),
    ])
    listData.value = res
    changes.value = chg.items || []
  } catch (err) {
    listData.value = null
    changes.value = []
    const parsed = extractError(err, '读取关注台账失败')
    errorCode.value = parsed.code
    errorMessage.value = parsed.message
  } finally {
    loading.value = false
  }
}

function selectPill(key: '' | WatchlistStatus): void {
  statusFilter.value = key
  void fetchAll()
}

function openEdit(item: WatchlistItem): void {
  editItem.value = item
  editOwner.value = item.owner || ''
  editTargetDeadline.value = item.target_deadline
  editNote.value = item.note || ''
  editVisible.value = true
}

async function saveEdit(): Promise<void> {
  if (!editItem.value) return
  savingEdit.value = true
  try {
    await watchlistApi.update(editItem.value.id, {
      owner: editOwner.value.trim() || null,
      target_deadline: editTargetDeadline.value || null,
      note: editNote.value.trim() || null,
    })
    editVisible.value = false
    ElMessage.success('已保存跟进信息，目标截止日变更已自动同步至申报日历')
    await fetchAll()
  } catch (err) {
    ElMessage.error(extractError(err, '更新台账失败').message)
  } finally {
    savingEdit.value = false
  }
}

async function handleTransition(item: WatchlistItem, target: WatchlistStatus): Promise<void> {
  const fromZh = STATUS_LABELS[item.status]
  const toZh = STATUS_LABELS[target]
  const isTerminalTarget = target === 'completed' || target === 'expired'
  try {
    await ElMessageBox.confirm(
      isTerminalTarget
        ? `确认将「${item.policy_title}」从「${fromZh}」流转至终态「${toZh}」？终态后不可回退。`
        : `确认将「${item.policy_title}」的状态从「${fromZh}」流转至「${toZh}」？`,
      '确认状态流转',
      {
        type: target === 'expired' ? 'warning' : 'info',
        confirmButtonText: '确认流转',
        cancelButtonText: '取消',
      },
    )
  } catch {
    return
  }

  try {
    await watchlistApi.update(item.id, { status: target })
    ElMessage.success(`状态已流转至「${toZh}」`)
    await fetchAll()
  } catch (err) {
    ElMessage.error(extractError(err, '状态流转失败').message)
  }
}

async function handleAcknowledge(item: WatchlistItem): Promise<void> {
  try {
    await watchlistApi.update(item.id, { acknowledge_change: true })
    ElMessage.success('已标记该政策变更提醒为已读')
    await fetchAll()
  } catch (err) {
    ElMessage.error(extractError(err, '操作失败').message)
  }
}

async function handleDelete(item: WatchlistItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `确认取消关注「${item.policy_title}」？未办结的自动派生申报日历待办将同步清理，操作快照写入审计日志。`,
      '取消关注',
      {
        type: 'warning',
        confirmButtonText: '确认取消关注',
        cancelButtonText: '保留',
      },
    )
  } catch {
    return
  }

  try {
    const res = await watchlistApi.remove(item.id)
    ElMessage.success(`已取消关注，清理 ${res.removed_calendar_obligations} 条未办结日历待办`)
    await fetchAll()
  } catch (err) {
    ElMessage.error(extractError(err, '取消关注失败').message)
  }
}

async function openHistory(item: WatchlistItem): Promise<void> {
  historyVisible.value = true
  loadingHistory.value = true
  historyItem.value = item
  historyEntries.value = []
  try {
    const res = await watchlistApi.history(item.id)
    historyItem.value = res.item
    historyEntries.value = res.history || []
  } catch (err) {
    ElMessage.error(extractError(err, '加载操作留痕失败').message)
  } finally {
    loadingHistory.value = false
  }
}

function openDiff(item: WatchlistItem): void {
  diffPolicyId.value = item.policy_id
  diffCompareTo.value = item.compare_policy_id
  diffPolicyTitle.value = item.policy_title
  diffOpen.value = true
}

onMounted(() => {
  void fetchAll()
})
</script>

<template>
  <div class="watchlist-page">
    <div class="page-head">
      <div>
        <h2>关注台账</h2>
        <p>五态单向流转、负责人与目标截止日追踪、只追加操作留痕与政策变更提醒（无变化不打扰）。</p>
      </div>
      <div class="head-actions">
        <el-button @click="router.push('/matches')">← 政策雷达</el-button>
        <el-button @click="router.push('/calendar')">查看申报日历</el-button>
        <el-button type="primary" :loading="loading" @click="fetchAll">刷新</el-button>
      </div>
    </div>

    <el-card v-if="!loading && errorCode === 'no_active_enterprise'" shadow="never" class="state-card">
      <el-empty description="尚未激活任何主体画像，请先建立并激活主体档案后再管理关注台账。">
        <el-button type="primary" @click="router.push('/enterprises')">前往主体画像</el-button>
      </el-empty>
    </el-card>

    <el-card v-else-if="!loading && errorCode === 'profile_not_confirmed'" shadow="never" class="state-card">
      <el-empty description="当前激活主体画像尚未完成确认，请先确认画像信息后再使用关注台账。">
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
      <div v-if="listData" class="pills-grid">
        <button
          v-for="pill in statePills"
          :key="pill.key || 'all'"
          type="button"
          class="pill-card"
          :class="[pill.tone, { active: statusFilter === pill.key }]"
          @click="selectPill(pill.key)"
        >
          <span class="pill-label">{{ pill.label }}</span>
          <span class="pill-num">{{ pill.count }}</span>
        </button>
      </div>

      <el-alert
        v-if="changes.length > 0"
        type="warning"
        show-icon
        :closable="false"
        class="changes-banner"
      >
        <template #title>
          检测到 <strong>{{ changes.length }}</strong> 条已认领政策存在状态或版本变更（未认领政策不提醒）：
        </template>
        <div class="change-chip-list">
          <div v-for="chg in changes" :key="chg.id" class="change-row">
            <span class="chg-title">{{ cleanPolicyTitle(chg.policy_title) }}</span>
            <span class="chg-desc">{{ chg.change_summary }}</span>
            <el-button size="small" link type="primary" @click="openDiff(chg)">
              查看条款差异
            </el-button>
            <el-button
              v-if="!chg.acknowledged"
              size="small"
              link
              type="info"
              @click="handleAcknowledge(chg)"
            >
              标记已读
            </el-button>
            <el-tag v-else size="small" type="info" effect="plain">已读</el-tag>
          </div>
        </div>
      </el-alert>

      <el-card shadow="never" class="filter-card">
        <div class="filter-row">
          <el-input
            v-model="keyword"
            clearable
            size="small"
            placeholder="搜政策标题 / 文号 / 负责人 / 备注"
            style="width: 280px"
            @keyup.enter="fetchAll"
            @clear="fetchAll"
          />
          <el-button size="small" type="primary" @click="fetchAll">筛选</el-button>
          <span v-if="listData" class="ent-chip">当前{{ subjectLabel }}：{{ listData.enterprise_name }}</span>
        </div>
      </el-card>

      <div v-loading="loading" class="list-wrap">
        <el-empty
          v-if="!loading && listData && listData.items.length === 0"
          description="当前暂无符合条件的关注台账记录，可在「政策匹配雷达」或政策详情页一键加入关注。"
        >
          <el-button type="primary" @click="router.push('/matches')">前往政策雷达认领</el-button>
        </el-empty>

        <el-card
          v-for="item in listData?.items || []"
          :key="item.id"
          shadow="never"
          class="watch-card"
          :class="{ 'is-expired-card': item.is_expired }"
        >
          <div class="card-top">
            <div class="card-main">
              <div class="title-row">
                <router-link :to="`/policies/${encodeURIComponent(item.policy_id)}`" class="policy-link">
                  {{ cleanPolicyTitle(item.policy_title) }}
                </router-link>
                <el-tag :type="statusTagType(item.status)" size="small" effect="dark">
                  {{ item.status_label }}
                </el-tag>
                <el-tag v-if="item.policy_inactive" type="danger" size="small" effect="light">
                  非现行 · [状态:{{ item.policy_status }}]
                </el-tag>
                <el-tag v-if="item.has_change && !item.acknowledged" type="warning" size="small" effect="plain">
                  有变更
                </el-tag>
              </div>
              <div class="meta-row">
                <span v-if="item.region_name">地区：{{ item.region_name }}</span>
                <span v-if="item.policy_type">类型：{{ item.policy_type }}</span>
                <span v-if="item.document_no">文号：{{ item.document_no }}</span>
                <span>负责人：{{ item.owner || '未指定' }}</span>
                <span>政策截止：{{ item.policy_deadline || '未固定' }}</span>
                <span>目标截止：{{ item.target_deadline || '未设置' }}</span>
                <span>更新：{{ formatTs(item.updated_at) }}</span>
              </div>
              <div v-if="item.note" class="note-line">备注：{{ item.note }}</div>
              <div v-if="item.is_expired && item.policy_inactive" class="expired-hint">
                失效警示：该政策当前为「{{ policyStatusText(item.policy_status) }}」，请核对官方最新替代文件。
              </div>
            </div>

            <div class="card-actions">
              <el-button
                v-for="nxt in item.allowed_next_statuses"
                :key="nxt"
                size="small"
                :type="nxt === 'expired' ? 'danger' : 'primary'"
                plain
                @click="handleTransition(item, nxt)"
              >
                转「{{ STATUS_LABELS[nxt] }}」
              </el-button>
              <el-tag v-if="item.is_terminal" size="small" type="info" effect="plain">
                终态只读
              </el-tag>
            </div>
          </div>

          <div class="card-foot">
            <div class="foot-left">
              <el-button size="small" link type="primary" :disabled="item.is_terminal" @click="openEdit(item)">
                编辑负责人 / 截止日
              </el-button>
              <el-button size="small" link type="primary" @click="openHistory(item)">
                操作留痕（{{ item.history_count }}）
              </el-button>
              <el-button size="small" link type="primary" @click="openDiff(item)">
                版本差异对照
              </el-button>
              <el-button
                size="small"
                link
                type="primary"
                @click="router.push({ path: '/handout', query: { policy_id: item.policy_id } })"
              >
                一页纸速递 →
              </el-button>
              <a
                v-if="safeExternalUrl(item.source_url)"
                :href="safeExternalUrl(item.source_url)!"
                target="_blank"
                rel="noopener noreferrer"
                class="ext-link"
              >
                官方原文 ↗
              </a>
            </div>
            <div class="foot-right">
              <el-button
                size="small"
                link
                type="danger"
                :disabled="item.status === 'completed'"
                @click="handleDelete(item)"
              >
                {{ item.status === 'completed' ? '已办结不可删除' : '取消关注' }}
              </el-button>
            </div>
          </div>
        </el-card>
      </div>
    </template>

    <el-dialog v-model="editVisible" title="编辑关注台账" width="480px" destroy-on-close>
      <el-form label-width="100px">
        <el-form-item label="负责人">
          <el-input v-model="editOwner" placeholder="如：政策申报专员 / 张三" maxlength="64" />
        </el-form-item>
        <el-form-item label="目标截止日">
          <el-date-picker
            v-model="editTargetDeadline"
            type="date"
            value-format="YYYY-MM-DD"
            placeholder="可选，变更将同步日历"
            style="width: 100%"
            clearable
          />
        </el-form-item>
        <el-form-item label="跟进备注">
          <el-input
            v-model="editNote"
            type="textarea"
            :rows="3"
            placeholder="记录当前材料进展或沟通事项（请勿录入敏感明细）"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="savingEdit" @click="saveEdit">保存并同步日历</el-button>
      </template>
    </el-dialog>

    <el-drawer
      v-model="historyVisible"
      :title="historyItem ? `操作留痕 · ${historyItem.policy_title}` : '操作留痕'"
      size="460px"
    >
      <div v-loading="loadingHistory" class="history-body">
        <el-empty v-if="!loadingHistory && historyEntries.length === 0" description="暂无留痕记录" />
        <el-timeline v-else>
          <el-timeline-item
            v-for="ev in historyEntries"
            :key="ev.seq"
            :timestamp="formatTs(ev.timestamp)"
            placement="top"
            :type="ev.action === 'status_transition' ? 'primary' : 'info'"
          >
            <div class="tl-card">
              <div class="tl-head">
                <strong>{{ ACTION_LABELS[ev.action] || ev.action }}</strong>
                <span class="tl-actor">操作人：{{ ev.actor }}</span>
              </div>
              <div v-if="ev.from_status || ev.to_status" class="tl-meta">
                <template v-if="ev.from_status">{{ STATUS_LABELS[ev.from_status as WatchlistStatus] || ev.from_status }} → </template>
                {{ STATUS_LABELS[(ev.to_status || '') as WatchlistStatus] || ev.to_status }}
              </div>
              <div v-if="formatChangeSummary(ev.changes)" class="tl-detail">
                {{ formatChangeSummary(ev.changes) }}
              </div>
              <div v-if="ev.note" class="tl-note">备注：{{ ev.note }}</div>
            </div>
          </el-timeline-item>
        </el-timeline>
      </div>
    </el-drawer>

    <ClauseDiffDrawer
      v-model="diffOpen"
      :policy-id="diffPolicyId"
      :compare-to="diffCompareTo"
      :policy-title="diffPolicyTitle"
    />

    <div class="disclaimer-bar">
      说明：本台账用于企业内部跟进已认领政策的申报状态与变更留痕，不替代官方审核；历史轨迹只追加不覆盖，已办结终态不可删除。
    </div>
  </div>
</template>

<style scoped>
.watchlist-page {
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
.filter-card {
  border-radius: 12px;
}

.pills-grid {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 10px;
}

.pill-card {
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
  font-size: 20px;
  font-weight: 800;
  color: var(--navy);
}

.pill-card.danger .pill-num {
  color: #dc2626;
}

.pill-card.success .pill-num {
  color: var(--green);
}

.pill-card.warning .pill-num {
  color: var(--amber);
}

.changes-banner {
  border-radius: 10px;
}

.change-chip-list {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.change-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 12.5px;
}

.chg-title {
  font-weight: 700;
  color: var(--navy);
}

.chg-desc {
  color: #92400e;
}

.filter-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.ent-chip {
  margin-left: auto;
  font-size: 12.5px;
  color: var(--mut);
}

.list-wrap {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 120px;
}

.watch-card {
  border-radius: 12px;
  border: 1px solid var(--line);
}

.watch-card.is-expired-card {
  border-color: var(--red);
  border-left: 4px solid var(--red);
  background: var(--red-soft);
}

.card-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  flex-wrap: wrap;
}

.card-main {
  flex: 1;
  min-width: 260px;
}

.title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.policy-link {
  font-size: 15px;
  font-weight: 700;
  color: var(--navy);
  text-decoration: none;
}

.policy-link:hover {
  color: var(--blue);
  text-decoration: underline;
}

.meta-row {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 12.5px;
  color: var(--mut);
}

.note-line {
  margin-top: 6px;
  font-size: 12.5px;
  color: var(--txt-sec);
}

.expired-hint {
  margin-top: 6px;
  font-size: 12.5px;
  color: #b91c1c;
  font-weight: 600;
}

.card-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.card-foot {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.foot-left {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.ext-link {
  font-size: 12.5px;
  color: var(--blue);
  text-decoration: none;
}

.ext-link:hover {
  text-decoration: underline;
}

.history-body {
  min-height: 160px;
}

.tl-card {
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 8px 12px;
}

.tl-head {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
  color: var(--navy);
}

.tl-actor {
  font-size: 12px;
  color: var(--mut);
}

.tl-meta,
.tl-detail,
.tl-note {
  margin-top: 4px;
  font-size: 12.5px;
  color: var(--txt-sec);
}

.disclaimer-bar {
  padding: 10px 14px;
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--line);
  border-radius: 10px;
  font-size: 12px;
  color: var(--mut);
}

@media (max-width: 1100px) {
  .pills-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@media (max-width: 680px) {
  .pills-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
