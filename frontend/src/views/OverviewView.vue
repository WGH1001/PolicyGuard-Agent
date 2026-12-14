<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { matchApi } from '@/api'
import type { MatchSummaryResponse } from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import { useProfileStore } from '@/stores/profile'
import ProfileCard from '@/components/ProfileCard.vue'

const router = useRouter()
const authStore = useAuthStore()
const profileStore = useProfileStore()

const matchSummary = ref<MatchSummaryResponse | null>(null)

const stats = computed(() => {
  const s = matchSummary.value
  const hasMatch = Boolean(s?.active && s?.confirmed)
  return [
    {
      label: '强相关政策',
      value: hasMatch ? String(s!.counts.strong) : '—',
      note: hasMatch ? '相关性 ≥ 0.70 · 点击查看' : '激活并确认画像后自动计算',
      clickable: true,
    },
    {
      label: '可能相关政策',
      value: hasMatch ? String(s!.counts.possible) : '—',
      note: hasMatch ? '相关性 0.40–0.69 · 点击查看' : '当前租户隔离统计',
      clickable: true,
    },
    {
      label: '临近截止（30天内）',
      value: hasMatch ? String(s!.due_soon_count) : '—',
      note: hasMatch ? `另有 ${s!.counts.closed_excluded} 条已关闭项默认隐藏` : '按真实截止日期计算',
      clickable: true,
    },
    {
      label: '共享政策库',
      value: '167',
      note: '131 篇有正文 · 36 篇仅外链',
      clickable: false,
    },
  ]
})

const greeting = computed(() => {
  const name = authStore.user?.display_name || authStore.user?.username || '用户'
  return `欢迎回来，${name}`
})

async function fetchSummary(): Promise<void> {
  try {
    matchSummary.value = await matchApi.summary()
  } catch {
    matchSummary.value = null
  }
}

onMounted(() => {
  if (!profileStore.loaded) {
    void profileStore.fetchActive()
  }
  void fetchSummary()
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
        <el-button type="primary" size="small" @click="router.push({ path: '/enterprises', query: { action: 'smart-intake' } })">
          智能建档
        </el-button>
        <el-button size="small" @click="router.push('/enterprises')">企业画像管理</el-button>
      </div>
    </div>

    <!-- 当前激活画像卡片 / 首次建档引导 -->
    <template v-if="profileStore.activeProfile">
      <div class="active-wrap">
        <div class="section-label">
          <span>当前激活企业画像</span>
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
          <div class="guide-title">尚未激活企业画像</div>
          <div class="guide-desc">
            输入企业名称（如「北京双湃智安」）即可 2 秒内生成轻量画像草稿，人工确认地区与行业后即可用于后续政策匹配。
          </div>
        </div>
        <div class="guide-actions">
          <el-button type="primary" @click="router.push({ path: '/enterprises', query: { action: 'smart-intake' } })">
            立即智能建档
          </el-button>
          <el-button @click="router.push('/enterprises')">前往企业列表</el-button>
        </div>
      </div>
    </el-card>

    <div class="stat-grid">
      <el-card
        v-for="item in stats"
        :key="item.label"
        shadow="never"
        class="stat-card"
        :class="{ clickable: item.clickable }"
        @click="item.clickable && router.push('/matches')"
      >
        <div class="stat-label">{{ item.label }}</div>
        <div class="stat-value">{{ item.value }}</div>
        <div class="stat-note">{{ item.note }}</div>
      </el-card>
    </div>

    <el-card shadow="never" class="flow-card">
      <template #header>
        <div class="card-head">
          <span>徐总演示主线（C1 → C2 → C4 → C5）</span>
          <el-tag type="primary" effect="plain">C4 匹配雷达已接入</el-tag>
        </div>
      </template>
      <div class="flow-steps">
        <div class="flow-step active-step" @click="router.push('/enterprises')">
          <div class="step-no">01</div>
          <div>
            <div class="step-title">企业画像</div>
            <div class="step-desc">录入地区、行业、政策类型、关键词与已有资质，确认后激活。</div>
          </div>
        </div>
        <div class="flow-step active-step" @click="router.push('/matches')">
          <div class="step-no">02</div>
          <div>
            <div class="step-title">政策匹配</div>
            <div class="step-desc">确定性权重打分，输出强匹配 / 可申报 / 低匹配。</div>
          </div>
        </div>
        <div class="flow-step">
          <div class="step-no">03</div>
          <div>
            <div class="step-title">五段解读</div>
            <div class="step-desc">政策原文 → 适用条件 → 材料 → 流程 → 风险提示。</div>
          </div>
        </div>
        <div class="flow-step">
          <div class="step-no">04</div>
          <div>
            <div class="step-title">材料清点</div>
            <div class="step-desc">按条件逐项核对，引用闸门保证逐字可回溯。</div>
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

.head-right {
  display: flex;
  gap: 8px;
  align-items: center;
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

.flow-step.active-step {
  border-color: #93c5fd;
  background: var(--blue-soft);
  cursor: pointer;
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

.stat-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
}

.stat-card {
  border-radius: 12px;
}

.stat-card.clickable {
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s;
}

.stat-card.clickable:hover {
  border-color: #93c5fd;
  box-shadow: 0 4px 12px rgba(37, 99, 235, 0.08);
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
  font-weight: 700;
  color: var(--navy);
}

.flow-steps {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
}

.flow-step {
  display: flex;
  gap: 10px;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: #f8fafc;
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
  line-height: 1.6;
}

@media (max-width: 1100px) {
  .stat-grid,
  .flow-steps {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
