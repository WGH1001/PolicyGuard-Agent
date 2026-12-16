<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import UsersManageView from '@/views/UsersManageView.vue'
import ModelConfigForm from '@/components/ModelConfigForm.vue'
import BrandingThemePanel from '@/components/BrandingThemePanel.vue'
import DictionaryPanel from '@/components/DictionaryPanel.vue'

const route = useRoute()
const router = useRouter()

const validTabs = ['users', 'branding', 'model', 'dictionaries'] as const
const LEGACY_TAB_ROUTES: Record<string, string> = {
  sources: '/admin/discovery',
  usage: '/admin/usage',
  audit: '/admin/audit',
}
const activeTab = ref<string>('users')

function syncTabFromRoute(rawTab: unknown): void {
  const tab = typeof rawTab === 'string' ? rawTab : ''
  if (tab in LEGACY_TAB_ROUTES) {
    void router.replace(LEGACY_TAB_ROUTES[tab])
    return
  }
  if (validTabs.includes(tab as (typeof validTabs)[number])) {
    activeTab.value = tab
  }
}

onMounted(() => {
  syncTabFromRoute(route.query.tab)
})

watch(
  () => route.query.tab,
  (nextTab) => {
    syncTabFromRoute(nextTab)
  },
)

function handleTabChange(name: string | number): void {
  void router.replace({ path: '/admin/settings', query: { tab: String(name) } })
}

function goUsagePage(): void {
  void router.push('/admin/usage')
}
</script>

<template>
  <div class="admin-settings">
    <div class="page-head">
      <div>
        <h2>系统设置</h2>
        <p>用户与部门、品牌与安全、个人模型配置及业务字典管理；仅系统管理员可访问。</p>
      </div>
      <el-tag type="warning" effect="plain">全局配置</el-tag>
    </div>

    <el-card shadow="never" class="settings-card">
      <el-tabs v-model="activeTab" @tab-change="handleTabChange">
        <el-tab-pane label="用户与部门" name="users">
          <UsersManageView />
        </el-tab-pane>

        <el-tab-pane label="品牌与安全" name="branding">
          <BrandingThemePanel />
        </el-tab-pane>

        <el-tab-pane label="模型配置" name="model">
          <el-alert
            type="info"
            :closable="false"
            show-icon
            class="tab-alert"
          >
            <template #default>
              <span>需要统计全链路 Token 消耗与参考成本？</span>
              <el-button type="primary" link @click="goUsagePage">前往「用量与成本」看板 →</el-button>
            </template>
          </el-alert>
          <ModelConfigForm />
        </el-tab-pane>

        <el-tab-pane label="字典" name="dictionaries">
          <DictionaryPanel />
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
