<script setup lang="ts">
import { computed } from 'vue'
import { useAuthStore } from '@/stores/auth'

const authStore = useAuthStore()

const stats = [
  { label: '政策库', value: '167', note: '131 篇有正文 · 36 篇仅外链' },
  { label: '条款坐标', value: '19,375', note: '逐字可回溯' },
  { label: '黄金条件', value: '177', note: '匹配回归基准' },
  { label: '来源台账', value: '14', note: '全局共享 · 仅管理员维护' },
]

const greeting = computed(() => {
  const name = authStore.user?.display_name || authStore.user?.username || '用户'
  return `欢迎回来，${name}`
})
</script>

<template>
  <div class="overview">
    <div class="page-head">
      <div>
        <h2>工作台</h2>
        <p>{{ greeting }} · 当前租户：{{ authStore.tenantName }} · 角色：{{ authStore.roleLabel }}</p>
      </div>
      <el-tag type="success" effect="plain">C0 基座已就绪</el-tag>
    </div>

    <div class="stat-grid">
      <el-card v-for="item in stats" :key="item.label" shadow="never" class="stat-card">
        <div class="stat-label">{{ item.label }}</div>
        <div class="stat-value">{{ item.value }}</div>
        <div class="stat-note">{{ item.note }}</div>
      </el-card>
    </div>

    <el-card shadow="never" class="flow-card">
      <template #header>
        <div class="card-head">
          <span>徐总演示主线（C1 → C2 → C4 → C5）</span>
          <el-tag type="info" effect="plain">待接入</el-tag>
        </div>
      </template>
      <div class="flow-steps">
        <div class="flow-step">
          <div class="step-no">01</div>
          <div>
            <div class="step-title">企业画像</div>
            <div class="step-desc">录入地区、行业、资质与人员规模，形成可匹配画像。</div>
          </div>
        </div>
        <div class="flow-step">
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
