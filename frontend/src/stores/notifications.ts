import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { notificationApi } from '@/api'
import type { NotificationCategory, NotificationItem } from '@/api/types'

function emptyCategoryCounts(): Record<NotificationCategory, number> {
  return {
    task_progress: 0,
    permission: 0,
    review: 0,
    policy_change: 0,
    other: 0,
  }
}

export const useNotificationStore = defineStore('notifications', () => {
  const items = ref<NotificationItem[]>([])
  const unreadCount = ref<number>(0)
  const categoryCounts = ref<Record<NotificationCategory, number>>(emptyCategoryCounts())
  const total = ref<number>(0)
  const loading = ref<boolean>(false)
  const drawerVisible = ref<boolean>(false)

  const hasUnread = computed(() => unreadCount.value > 0)

  async function fetchNotifications(params?: {
    category?: NotificationCategory | ''
    unread_only?: boolean
    page?: number
    page_size?: number
  }): Promise<void> {
    loading.value = true
    try {
      const res = await notificationApi.list({
        category: params?.category || undefined,
        unread_only: params?.unread_only || false,
        page: params?.page ?? 1,
        page_size: params?.page_size ?? 20,
      })
      items.value = res.items || []
      unreadCount.value = Number(res.unread_count || 0)
      categoryCounts.value = {
        ...emptyCategoryCounts(),
        ...(res.category_counts || {}),
      }
      total.value = Number(res.total || 0)
    } catch {
      // 通知拉取失败不打扰主业务流程
    } finally {
      loading.value = false
    }
  }

  async function refreshUnreadCount(): Promise<void> {
    try {
      const res = await notificationApi.list({ page: 1, page_size: 1 })
      unreadCount.value = Number(res.unread_count || 0)
      categoryCounts.value = {
        ...emptyCategoryCounts(),
        ...(res.category_counts || {}),
      }
    } catch {
      // 静默忽略
    }
  }

  async function markRead(notificationId: string): Promise<void> {
    const updated = await notificationApi.markRead(notificationId)
    const target = items.value.find((it) => it.notification_id === notificationId)
    if (target && !target.is_read) {
      target.is_read = true
      target.read_at = updated.read_at
      unreadCount.value = Math.max(0, unreadCount.value - 1)
      const cat = target.category
      if (cat in categoryCounts.value) {
        categoryCounts.value[cat] = Math.max(0, categoryCounts.value[cat] - 1)
      }
    }
  }

  async function markAllRead(category?: NotificationCategory): Promise<void> {
    const res = await notificationApi.markAllRead(category)
    unreadCount.value = Number(res.unread_count || 0)
    for (const it of items.value) {
      if (!category || it.category === category) {
        it.is_read = true
      }
    }
    if (category) {
      categoryCounts.value[category] = 0
    } else {
      categoryCounts.value = emptyCategoryCounts()
    }
  }

  function openDrawer(): void {
    drawerVisible.value = true
  }

  function reset(): void {
    items.value = []
    unreadCount.value = 0
    categoryCounts.value = emptyCategoryCounts()
    total.value = 0
    loading.value = false
    drawerVisible.value = false
  }

  return {
    items,
    unreadCount,
    categoryCounts,
    total,
    loading,
    drawerVisible,
    hasUnread,
    fetchNotifications,
    refreshUnreadCount,
    markRead,
    markAllRead,
    openDrawer,
    reset,
  }
})
