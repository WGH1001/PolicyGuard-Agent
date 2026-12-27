<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import type { NotificationCategory, NotificationItem } from '@/api/types'
import { useNotificationStore } from '@/stores/notifications'
import { cleanPolicyTitle } from '@/utils/policyTitle'

const router = useRouter()
const notificationStore = useNotificationStore()

const activeCategory = ref<'all' | NotificationCategory>('all')
const unreadOnly = ref<boolean>(false)
const currentPage = ref<number>(1)

const CATEGORY_TABS: Array<{ key: 'all' | NotificationCategory; label: string }> = [
  { key: 'all', label: '全部' },
  { key: 'policy_change', label: '政策更新' },
  { key: 'task_progress', label: '任务进度' },
  { key: 'review', label: '审核流转' },
  { key: 'permission', label: '权限安全' },
  { key: 'other', label: '变更与提醒' },
]

const CATEGORY_META: Record<string, { label: string; type: 'primary' | 'success' | 'warning' | 'info' }> = {
  policy_change: { label: '政策更新', type: 'warning' },
  task_progress: { label: '任务进度', type: 'primary' },
  review: { label: '审核流转', type: 'warning' },
  permission: { label: '权限安全', type: 'success' },
  other: { label: '变更与提醒', type: 'info' },
}

function displayNotifTitle(item: NotificationItem): string {
  if (item.category === 'policy_change') {
    return cleanPolicyTitle(item.title)
  }
  return item.title
}

function tabUnread(key: 'all' | NotificationCategory): number {
  if (key === 'all') return notificationStore.unreadCount
  return notificationStore.categoryCounts[key] || 0
}

function formatTime(iso?: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso.slice(5, 16).replace('T', ' ')
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  const hh = String(d.getHours()).padStart(2, '0')
  const mi = String(d.getMinutes()).padStart(2, '0')
  return `${mm}-${dd} ${hh}:${mi}`
}

async function reload(): Promise<void> {
  await notificationStore.fetchNotifications({
    category: activeCategory.value === 'all' ? '' : activeCategory.value,
    unread_only: unreadOnly.value,
    page: currentPage.value,
    page_size: 20,
  })
}

async function handleMarkAllRead(): Promise<void> {
  try {
    const cat = activeCategory.value === 'all' ? undefined : activeCategory.value
    await notificationStore.markAllRead(cat)
    ElMessage.success(cat ? '当前分类已全部标为已读' : '全部通知已标为已读')
  } catch {
    ElMessage.error('批量标记已读失败')
  }
}

async function handleItemClick(item: NotificationItem): Promise<void> {
  if (!item.is_read) {
    try {
      await notificationStore.markRead(item.notification_id)
    } catch {
      // 忽略单条已读网络抖动
    }
  }
  if (item.link_path && item.link_path.startsWith('/')) {
    notificationStore.drawerVisible = false
    await router.push(item.link_path)
  }
}

watch(
  () => notificationStore.drawerVisible,
  (visible) => {
    if (visible) {
      currentPage.value = 1
      void reload()
    }
  },
)

watch([activeCategory, unreadOnly], () => {
  currentPage.value = 1
  if (notificationStore.drawerVisible) {
    void reload()
  }
})
</script>

<template>
  <el-drawer
    v-model="notificationStore.drawerVisible"
    title="消息通知中心"
    size="440px"
    destroy-on-close
  >
    <div class="notif-toolbar">
      <div class="cat-pills">
        <button
          v-for="tab in CATEGORY_TABS"
          :key="tab.key"
          type="button"
          class="cat-pill"
          :class="{ active: activeCategory === tab.key }"
          @click="activeCategory = tab.key"
        >
          <span>{{ tab.label }}</span>
          <span v-if="tabUnread(tab.key) > 0" class="pill-count">{{ tabUnread(tab.key) }}</span>
        </button>
      </div>

      <div class="toolbar-actions">
        <el-switch v-model="unreadOnly" active-text="仅未读" size="small" />
        <el-button size="small" plain :disabled="notificationStore.unreadCount === 0" @click="handleMarkAllRead">
          全部已读
        </el-button>
      </div>
    </div>

    <div v-loading="notificationStore.loading" class="notif-list">
      <el-empty v-if="notificationStore.items.length === 0" description="暂无消息通知" :image-size="72" />

      <div
        v-for="item in notificationStore.items"
        :key="item.notification_id"
        class="notif-card"
        :class="{ unread: !item.is_read }"
        @click="handleItemClick(item)"
      >
        <div class="notif-top">
          <div class="notif-meta">
            <span v-if="!item.is_read" class="unread-dot"></span>
            <el-tag :type="CATEGORY_META[item.category]?.type || 'info'" size="small" effect="plain">
              {{ CATEGORY_META[item.category]?.label || item.category }}
            </el-tag>
          </div>
          <span class="notif-time">{{ formatTime(item.created_at) }}</span>
        </div>
        <div class="notif-title">{{ displayNotifTitle(item) }}</div>
        <div class="notif-content">{{ item.content }}</div>
      </div>
    </div>

    <div v-if="notificationStore.total > 20" class="notif-pager">
      <el-pagination
        v-model:current-page="currentPage"
        :page-size="20"
        :total="notificationStore.total"
        layout="prev, pager, next"
        small
        @current-change="reload"
      />
    </div>
  </el-drawer>
</template>

<style scoped>
.notif-toolbar {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-bottom: 12px;
  margin-bottom: 12px;
  border-bottom: 1px solid var(--line);
}

.cat-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.cat-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  border-radius: 99px;
  border: 1px solid var(--line);
  background: var(--card);
  color: var(--txt-sec);
  font-size: 12px;
  cursor: pointer;
}

.cat-pill.active {
  border-color: var(--blue);
  background: var(--blue-soft);
  color: var(--blue);
  font-weight: 700;
}

.pill-count {
  min-width: 16px;
  height: 16px;
  padding: 0 5px;
  border-radius: 99px;
  background: var(--red);
  color: #fff;
  font-size: 10.5px;
  font-weight: 700;
  line-height: 16px;
  text-align: center;
}

.toolbar-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.notif-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.notif-card {
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--card);
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.notif-card:hover {
  border-color: var(--blue);
}

.notif-card.unread {
  border-left: 3px solid var(--blue);
  background: var(--blue-soft);
}

.notif-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 6px;
}

.notif-meta {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.unread-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--red);
}

.notif-time {
  font-size: 11.5px;
  color: var(--mut);
}

.notif-title {
  font-size: 13.5px;
  font-weight: 700;
  color: var(--navy);
}

.notif-content {
  margin-top: 4px;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--txt-sec);
}

.notif-pager {
  margin-top: 14px;
  display: flex;
  justify-content: center;
}
</style>
