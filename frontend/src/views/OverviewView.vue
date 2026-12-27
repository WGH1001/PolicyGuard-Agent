<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  calendarApi,
  matchApi,
  policyLibraryApi,
  reviewApi,
  sourceApi,
  watchlistApi,
} from '@/api'
import type {
  CalendarCounts,
  MatchSummaryResponse,
  PolicyListCounts,
  WatchlistCounts,
} from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import { useProfileStore } from '@/stores/profile'
import ProfileCard from '@/components/ProfileCard.vue'

const router = useRouter()
const authStore = useAuthStore()
const profileStore = useProfileStore()

const quickName = ref('')
const matchSummary = ref<MatchSummaryResponse | null>(null)
const policyCounts = ref<PolicyListCounts | null>(null)
const calendarCounts = ref<CalendarCounts | null>(null)
const watchCounts = ref<WatchlistCounts | null>(null)
const changeTotal = ref<number | null>(null)
const pendingReviews = ref<number | null>(null)
const sourceStats = ref<{ total: number; check_alert: number } | null>(null)

const hasConfirmedActive = computed(() =>
  Boolean(matchSummary.value?.active && matchSummary.value?.confirmed),
)

const calendarAlertTotal = computed(() => {
  const c = calendarCounts.value
  if (!c) return 0
  return (c.overdue || 0) + (c['T-1'] || 0) + (c['T-3'] || 0) + (c['T-7'] || 0) + (c['T-30'] || 0)
})

const urgentLabel = computed(() => {
  const c = calendarCounts.value
  if (!c) return '激活并确认画像后自动汇总'
  if (c.overdue > 0) return `含已逾期 ${c.overdue} 条`
  if (c['T-1'] > 0) return `最近：T-1（${c['T-1']} 条）`
  if (c['T-3'] > 0) return `最近：T-3（${c['T-3']} 条）`
  if (c['T-7'] > 0) return `最近：T-7（${c['T-7']} 条）`
  if (c['T-30'] > 0) return `最近：T-30（${c['T-30']} 条）`
  return '暂无 30 天内紧急待办'
})

const statsCards = computed(() => {
  const ms = matchSummary.value
  const pc = policyCounts.value
  const wc = watchCounts.value
  const ready = hasConfirmedActive.value

  const cards = [
    {
      label: '匹配雷达（强 / 可能）',
      value: ready ? `${ms!.counts.strong} / ${ms!.counts.possible}` : '—',
      note: ready ? `默认隐藏 ${ms!.counts.closed_excluded} 条已关闭项 · 点击查看` : '激活并确认画像后自动计算',
      tone: 'blue',
      to: '/matches',
    },
    {
      label: '日历待办预警',
      value: ready && calendarCounts.value ? String(calendarAlertTotal.value) : '—',
      note: ready ? urgentLabel.value : 'T-30 / 7 / 3 / 1 确定性倒计时',
      tone: calendarAlertTotal.value > 0 ? 'warn' : 'ok',
      to: '/calendar',
    },
    {
      label: '关注台账与变更',
      value: ready && wc ? String(wc.total) : '—',
      note: ready && wc
        ? `失效警示 ${wc.expired_warning} 条 · 变更提醒 ${changeTotal.value ?? 0} 条`
        : '五态单向流转与只追加留痕',
      tone: (changeTotal.value ?? 0) > 0 ? 'warn' : 'default',
      to: '/watchlist',
    },
    {
      label: '共享政策库',
      value: pc ? String(pc.total_all) : '—',
      note: pc ? `${pc.full_text_count} 篇有正文 · ${pc.link_only_count} 篇仅外链` : '正在加载全局政策库统计…',
      tone: 'ok',
      to: '/policies',
    },
  ]

  if (authStore.isReviewer) {
    cards.push({
      label: '待人工复核',
      value: pendingReviews.value !== null ? String(pendingReviews.value) : '—',
      note: '引用失败或语义待核验解读草稿',
      tone: (pendingReviews.value ?? 0) > 0 ? 'warn' : 'default',
      to: '/admin/review',
    })
  }
  if (authStore.isAdmin) {
    cards.push({
      label: '官方来源台账',
      value: sourceStats.value ? String(sourceStats.value.total) : '—',
      note: sourceStats.value
        ? (sourceStats.value.check_alert > 0
          ? `含 ${sourceStats.value.check_alert} 条待排查来源`
          : '全部已启用渠道检查正常')
        : '官方白名单与连通性治理',
      tone: (sourceStats.value?.check_alert ?? 0) > 0 ? 'warn' : 'default',
      to: '/admin/discovery',
    })
  }
  return cards
})

const flowSteps = [
  { no: '01', title: '主体画像建档', desc: '支持企业与高校科研团队轻量建档，确认后激活。', to: '/enterprises' },
  { no: '02', title: '确定性匹配雷达', desc: '地区/行业/窗口三重筛选，权重透明可解释。', to: '/matches' },
  { no: '03', title: '五段解读与自评', desc: '条款三联逐字核验 + 适用条件仅汇总缺项。', to: '/policies' },
  { no: '04', title: '可溯源政策问答', desc: '自主工具检索 + 原文逐字核验 + 联网动态补充。', to: '/qa' },
  { no: '05', title: '台账与申报日历', desc: '五态单向流转、变更追踪与 T-30/7/3/1 提醒。', to: '/calendar' },
  { no: '06', title: '一页纸 A4 速递', desc: '仅读已发布解读，含倾斜水印与离线二维码。', to: '/handout' },
]

const greeting = computed(() => {
  const name = authStore.user?.display_name || authStore.user?.username || '用户'
  return `欢迎回来，${name}`
})

function startQuickIntake(): void {
  const name = quickName.value.trim()
  if (name) {
    void router.push({ path: '/enterprises', query: { action: 'smart-intake', name } })
  } else {
    void router.push({ path: '/enterprises', query: { action: 'smart-intake' } })
  }
}

async function fetchDashboard(): Promise<void> {
  // 先并发拉取全局共享统计与匹配摘要（不触发依赖已确认画像的 404/409 无效请求）
  const baseTasks: Array<Promise<unknown>> = [
    policyLibraryApi.list({ page: 1, page_size: 1 }),
    matchApi.summary(),
  ]
  if (authStore.isReviewer) {
    baseTasks.push(reviewApi.list({ status: 'pending' }))
  }
  if (authStore.isAdmin) {
    baseTasks.push(sourceApi.list())
  }

  const results = await Promise.allSettled(baseTasks)
  const polRes = results[0]
  if (polRes.status === 'fulfilled') {
    policyCounts.value = (polRes.value as { counts: PolicyListCounts }).counts
  }
  const matchRes = results[1]
  if (matchRes.status === 'fulfilled') {
    matchSummary.value = matchRes.value as MatchSummaryResponse
  } else {
    matchSummary.value = null
  }

  let cursor = 2
  if (authStore.isReviewer) {
    const revRes = results[cursor++]
    if (revRes.status === 'fulfilled') {
      pendingReviews.value = (revRes.value as { pending_count: number }).pending_count
    }
  }
  if (authStore.isAdmin) {
    const srcRes = results[cursor++]
    if (srcRes.status === 'fulfilled') {
      const sc = (srcRes.value as { counts: { total: number; check_alert: number } }).counts
      sourceStats.value = { total: sc.total, check_alert: sc.check_alert }
    }
  }

  // 仅当确认存在已确认激活画像时才拉取日历/台账/变更，确保首屏零无效红错请求
  if (matchSummary.value?.active && matchSummary.value?.confirmed) {
    const [calRes, wlRes, chgRes] = await Promise.allSettled([
      calendarApi.list(),
      watchlistApi.list(),
      watchlistApi.changes(),
    ])
    if (calRes.status === 'fulfilled') {
      calendarCounts.value = calRes.value.counts
    }
    if (wlRes.status === 'fulfilled') {
      watchCounts.value = wlRes.value.counts
    }
    if (chgRes.status === 'fulfilled') {
      changeTotal.value = chgRes.value.total
    }
  } else {
    calendarCounts.value = null
    watchCounts.value = null
    changeTotal.value = null
  }
}

onMounted(() => {
  if (!profileStore.loaded) {
    void profileStore.fetchActive()
  }
  void fetchDashboard()
})
</script>

<template>
  <div class="overview">
    <div class="page-head">
      <div>
        <h2>工作台</h2>
        <p>{{ greeting }} · 当前租户：{{ authStore.tenantName }} · 角色：{{ authStore.roleLabel }}</p>
      </div>
      <div class="head-right">
        <el-input
          v-model="quickName"
          size="small"
          clearable
          placeholder="输入企业或科研团队名称，如：北京双湃智安"
          style="width: 260px"
          @keyup.enter="startQuickIntake"
        />
        <el-button type="primary" size="small" @click="startQuickIntake">
          一键智能建档 →
        </el-button>
      </div>
    </div>

    <template v-if="profileStore.activeProfile">
      <div class="active-wrap">
        <div class="section-label">
          <span>
            {{
              profileStore.activeProfile.subject_type === 'research_team'
                ? '当前激活科研团队画像'
                : '当前激活企业画像'
            }}
          </span>
          <el-button link type="primary" size="small" @click="router.push('/enterprises')">
            切换或编辑 →
          </el-button>
        </div>
        <ProfileCard :item="profileStore.activeProfile" compact />
      </div>
    </template>
    <el-card v-else shadow="never" class="guide-card">
      <div class="guide-body">
        <div>
          <div class="guide-title">尚未激活主体画像</div>
          <div class="guide-desc">
            输入企业或高校科研团队名称即可生成轻量画像草稿，人工确认地区与行业后解锁匹配、自评、台账与速递。
          </div>
        </div>
        <div class="guide-actions">
          <el-button type="primary" @click="startQuickIntake">立即智能建档</el-button>
          <el-button @click="router.push('/enterprises')">前往主体列表</el-button>
        </div>
      </div>
    </el-card>

    <div class="stat-grid">
      <el-card
        v-for="item in statsCards"
        :key="item.label"
        shadow="never"
        class="stat-card clickable"
        :class="`tone-${item.tone}`"
        @click="router.push(item.to)"
      >
        <div class="stat-label">{{ item.label }}</div>
        <div class="stat-value">{{ item.value }}</div>
        <div class="stat-note">{{ item.note }}</div>
      </el-card>
    </div>

    <el-card shadow="never" class="flow-card">
      <template #header>
        <div class="card-head">
          <span>全链路预审工作流（画像 → 雷达 → 解读自评 → 问答 → 台账日历 → 速递）</span>
          <el-tag type="success" effect="plain">核心闭环已打通</el-tag>
        </div>
      </template>
      <div class="flow-steps">
        <div
          v-for="step in flowSteps"
          :key="step.no"
          class="flow-step active-step"
          @click="router.push(step.to)"
        >
          <div class="step-no">{{ step.no }}</div>
          <div>
            <div class="step-title">{{ step.title }}</div>
            <div class="step-desc">{{ step.desc }}</div>
          </div>
        </div>
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.overview {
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

.head-right {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}

.active-wrap {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.section-label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  font-weight: 700;
  color: var(--navy);
}

.guide-card {
  border-radius: 12px;
  border: 1px dashed #93c5fd;
  background: var(--blue-soft);
}

.guide-body {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.guide-title {
  font-size: 15px;
  font-weight: 700;
  color: var(--navy);
}

.guide-desc {
  margin-top: 4px;
  font-size: 13px;
  color: var(--txt-sec);
}

.guide-actions {
  display: flex;
  gap: 10px;
}

.stat-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px;
}

.stat-card {
  border-radius: 12px;
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s;
}

.stat-card:hover {
  border-color: #93c5fd;
  box-shadow: 0 4px 12px rgba(37, 99, 235, 0.08);
}

.stat-card.tone-warn .stat-value {
  color: #d97706;
}

.stat-card.tone-ok .stat-value {
  color: var(--green);
}

.stat-card.tone-blue .stat-value {
  color: var(--blue);
}

.stat-label {
  font-size: 12.5px;
  color: var(--mut);
}

.stat-value {
  margin-top: 6px;
  font-size: 26px;
  font-weight: 800;
  color: var(--navy);
  letter-spacing: -0.5px;
}

.stat-note {
  margin-top: 4px;
  font-size: 12px;
  color: #94a3b8;
}

.flow-card {
  border-radius: 12px;
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  font-weight: 700;
  color: var(--navy);
}

.flow-steps {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.flow-step {
  display: flex;
  gap: 10px;
  padding: 14px;
  border: 1px solid #bfdbfe;
  border-radius: 10px;
  background: #f8fafc;
  cursor: pointer;
  transition: all 0.15s;
}

.flow-step:hover {
  background: var(--blue-soft);
  border-color: var(--blue);
}

.step-no {
  font-size: 12px;
  font-weight: 800;
  color: var(--blue);
}

.step-title {
  font-size: 13.5px;
  font-weight: 700;
  color: var(--navy);
}

.step-desc {
  margin-top: 4px;
  font-size: 12px;
  color: var(--mut);
  line-height: 1.55;
}

@media (max-width: 1100px) {
  .stat-grid,
  .flow-steps {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 680px) {
  .stat-grid,
  .flow-steps {
    grid-template-columns: 1fr;
  }
}
</style>
