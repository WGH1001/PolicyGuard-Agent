<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import UsersManageView from '@/views/UsersManageView.vue'
import AuditLogView from '@/views/AuditLogView.vue'
import ModelConfigForm from '@/components/ModelConfigForm.vue'
import SourcesPanel from '@/components/SourcesPanel.vue'
import BrandingThemePanel from '@/components/BrandingThemePanel.vue'

const route = useRoute()
const router = useRouter()

const validTabs = ['users', 'audit', 'branding', 'model', 'sources', 'dictionaries'] as const
const activeTab = ref<string>('users')

onMounted(() => {
  const tab = typeof route.query.tab === 'string' ? route.query.tab : ''
  if (validTabs.includes(tab as (typeof validTabs)[number])) {
    activeTab.value = tab
  }
})

function handleTabChange(name: string | number): void {
  void router.replace({ path: '/admin/settings', query: { tab: String(name) } })
}

const dictionaryRows = [
  { name: '地区字典', count: '6 项', note: '辽宁及演示地区' },
  { name: '行业字典', count: '8 项', note: '与政策行业映射 32 条' },
  { name: '申报窗口', count: '7 项', note: '常年 / 分批 / 截止日期' },
]
</script>

<template>
  <div class="admin-settings">
    <div class="page-head">
      <div>
        <h2>系统设置</h2>
        <p>用户/部门、审计日志、个人模型配置、政策来源与字典；仅系统管理员可访问。</p>
      </div>
      <el-tag type="warning" effect="plain">全局配置</el-tag>
    </div>

    <el-card shadow="never" class="settings-card">
      <el-tabs v-model="activeTab" @tab-change="handleTabChange">
        <el-tab-pane label="用户与部门" name="users">
          <UsersManageView />
        </el-tab-pane>

        <el-tab-pane label="审计日志" name="audit">
          <AuditLogView />
        </el-tab-pane>

        <el-tab-pane label="品牌与安全" name="branding">
          <BrandingThemePanel />
        </el-tab-pane>

        <el-tab-pane label="模型配置" name="model">
          <ModelConfigForm />
        </el-tab-pane>

        <el-tab-pane label="政策来源" name="sources">
          <SourcesPanel />
        </el-tab-pane>

        <el-tab-pane label="字典" name="dictionaries">
          <el-table :data="dictionaryRows" size="small" border>
            <el-table-column prop="name" label="字典" width="160" />
            <el-table-column prop="count" label="数量" width="120" />
            <el-table-column prop="note" label="说明" />
          </el-table>
          <div class="tab-note">功能/用户分组字典与全站搜索筛选排序在 C8.5 统一补齐。</div>
        </el-tab-pane>
      </el-tabs>
    </el-card>
  </div>
</template>

<style scoped>
.admin-settings {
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

.settings-card {
  border-radius: 12px;
}

.tab-alert {
  margin-bottom: 14px;
  border-radius: 8px;
}

.tab-note {
  margin-top: 12px;
  font-size: 12px;
  color: #94a3b8;
}
</style>
