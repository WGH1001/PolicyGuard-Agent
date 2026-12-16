<script setup lang="ts">
import SourcesPanel from '@/components/SourcesPanel.vue'

defineOptions({ name: 'AdminDiscoveryView' })
</script>

<template>
  <div class="admin-discovery">
    <div class="page-head">
      <div>
        <h2>政策发现与来源治理</h2>
        <p>管理官方白名单来源台账、重点地区栏目巡检、AI 智能政策发现与候选审核入库；仅系统管理员可操作。</p>
      </div>
      <el-tag type="primary" effect="plain">全球共享库</el-tag>
    </div>

    <el-card shadow="never" class="panel-card">
      <SourcesPanel />
    </el-card>
  </div>
</template>

<style scoped>
.admin-discovery {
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
