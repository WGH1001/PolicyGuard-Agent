<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import UsersManageView from '@/views/UsersManageView.vue'
import AuditLogView from '@/views/AuditLogView.vue'
import ModelConfigForm from '@/components/ModelConfigForm.vue'

const route = useRoute()
const router = useRouter()

const validTabs = ['users', 'audit', 'model', 'sources', 'dictionaries'] as const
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

const sourceRows = [
  { name: '政策来源台账', count: '14 条', note: '含来源名称、链接、采集日期、SHA' },
  { name: '语料来源', count: '1 条', note: '演示语料来源，单独标记' },
  { name: '政策', count: '167 篇', note: '131 篇有正文 · 36 篇仅外链' },
  { name: '政策文件', count: '341 个', note: '文件 SHA 全量校验通过' },
  { name: '条款坐标', count: '19,375 条', note: '18,739 辽宁 + 246 fixture + 390 补充' },
  { name: '黄金条件', count: '177 条', note: '引用 SHA 全量校验通过' },
]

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

        <el-tab-pane label="模型配置" name="model">
          <ModelConfigForm />
        </el-tab-pane>

        <el-tab-pane label="政策来源" name="sources">
          <el-alert
            type="info"
            :closable="false"
            show-icon
            title="政策库、条款与来源台账全局共享，仅系统管理员维护与复核；企业画像、匹配、台账、问答按租户隔离。"
            class="tab-alert"
          />
          <el-table :data="sourceRows" size="small" border>
            <el-table-column prop="name" label="资产" width="160" />
            <el-table-column prop="count" label="数量" width="120" />
            <el-table-column prop="note" label="说明" />
          </el-table>
          <div class="tab-note">
            数据包：data/migration/pi_export_20261211（VERIFY.json.ok=true，76 MB，不入 git）。
          </div>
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
