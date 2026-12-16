<script setup lang="ts">
import UsageCostPanel from '@/components/UsageCostPanel.vue'

defineOptions({ name: 'AdminUsageView' })
</script>

<template>
  <div class="admin-usage">
    <div class="page-head">
      <div>
        <h2>用量与成本</h2>
        <p>按模块、模型与租户统计全链路模型 Token 消耗及参考成本；仅系统管理员可访问。</p>
      </div>
      <el-tag type="warning" effect="plain">平台计量</el-tag>
    </div>

    <el-card shadow="never" class="panel-card">
      <UsageCostPanel />
    </el-card>
  </div>
</template>

<style scoped>
.admin-usage {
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

.panel-card {
  border-radius: 12px;
}
</style>
