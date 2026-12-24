<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import {
  Aim,
  Bell,
  Calendar,
  ChatDotRound,
  Collection,
  Compass,
  DataAnalysis,
  Document,
  House,
  Key,
  List,
  OfficeBuilding,
  Search,
  Setting,
  Star,
  User,
} from '@element-plus/icons-vue'
import { authApi } from '@/api'
import { useAuthStore } from '@/stores/auth'
import { useAppStore } from '@/stores/app'
import { BRAND_THEME_OPTIONS, useBrandingStore } from '@/stores/branding'
import { useNotificationStore } from '@/stores/notifications'
import { useProfileStore } from '@/stores/profile'
import ModelConfigForm from '@/components/ModelConfigForm.vue'
import NotificationDrawer from '@/components/NotificationDrawer.vue'
import type { BrandTheme } from '@/api/types'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const appStore = useAppStore()
const brandingStore = useBrandingStore()
const notificationStore = useNotificationStore()
const profileStore = useProfileStore()
const globalSearchText = ref<string>('')

function handleGlobalSearch(): void {
  const q = globalSearchText.value.trim()
  if (!q) return
  void router.push({ path: '/search', query: { q } })
}

const isStandalonePage = computed(
  () => route.path === '/login' || Boolean(route.meta.public),
)

// ?embed=1 内嵌模式：收起侧栏
const embedLatched = ref<boolean>(
  typeof window !== 'undefined' &&
    new URLSearchParams(window.location.search).get('embed') === '1',
)
const isEmbedMode = computed<boolean>(() => {
  if (route.query.embed === '1' || route.query.embed === 'true') {
    embedLatched.value = true
    return true
  }
  if (route.query.embed === '0' || route.query.embed === 'false') {
    embedLatched.value = false
    return false
  }
  return embedLatched.value
})

const activeMenuPath = computed(() => {
  if (route.path.startsWith('/policies/')) return '/policies'
  return route.path
})

const modelConfigDialogVisible = ref(false)

function currentPageTitle(): string | undefined {
  return typeof route.meta.title === 'string' ? route.meta.title : undefined
}

function switchPersonalTheme(theme: BrandTheme | null): void {
  brandingStore.setPersonalTheme(theme, currentPageTitle())
  ElMessage.success(theme ? '已切换本地预览主题' : '已恢复跟随平台默认主题')
}

async function handleUserCommand(cmd: string): Promise<void> {
  if (cmd === 'model-config') {
    modelConfigDialogVisible.value = true
    return
  }
  if (cmd === 'settings') {
    router.push('/admin/settings')
    return
  }
  if (cmd === 'audit') {
    router.push('/admin/audit')
    return
  }
  if (cmd === 'change-password') {
    router.push('/change-password')
    return
  }
  if (cmd === 'logout') {
    if (authStore.isAdmin) {
      await authApi.logout().catch(() => {})
    }
    profileStore.clear()
    authStore.logout()
    ElMessage.info('已安全退出登录')
    router.push('/login')
  }
}

watch(
  () => [route.meta.title, brandingStore.branding.brand_title] as const,
  ([pageTitle]) => {
    brandingStore.applyThemeAndTitle(typeof pageTitle === 'string' ? pageTitle : undefined)
  },
)

watch(
  () => [authStore.isAuthenticated, isStandalonePage.value] as const,
  ([authed, standalone]) => {
    if (authed && !standalone) {
      void authStore.refreshMe()
      void authStore.fetchTenants()
      void profileStore.fetchActive()
      void notificationStore.refreshUnreadCount()
    }
  },
)

onMounted(() => {
  void appStore.fetchUiConfig()
  void brandingStore.fetchBranding(currentPageTitle())
  if (authStore.isAuthenticated && !isStandalonePage.value) {
    void authStore.refreshMe()
    void authStore.fetchTenants()
    void profileStore.fetchActive()
    void notificationStore.refreshUnreadCount()
  }
})
</script>

<template>
  <el-config-provider :locale="zhCn">
    <router-view v-if="isStandalonePage" />

    <div v-else class="app-shell" :class="{ 'is-embed': isEmbedMode }">
    <header class="app-header">
      <div class="brand-area" @click="router.push('/overview')">
        <span class="brand-logo">
          <img
            v-if="brandingStore.branding.brand_logo_preset === 'custom' && brandingStore.branding.brand_logo_data_url"
            :src="brandingStore.branding.brand_logo_data_url"
            :alt="brandingStore.branding.brand_title"
            class="brand-logo-img"
          />
          <svg
            v-else-if="brandingStore.branding.brand_logo_preset === 'compass'"
            viewBox="0 0 24 24"
            width="18"
            height="18"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
          >
            <circle cx="12" cy="12" r="9" />
            <polygon points="10,10 16,8 14,14 8,16" fill="currentColor" />
          </svg>
          <svg
            v-else-if="brandingStore.branding.brand_logo_preset === 'seal'"
            viewBox="0 0 24 24"
            width="18"
            height="18"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
          >
            <rect x="4" y="4" width="16" height="16" rx="2" />
            <path d="M8 9h8M8 12h8M8 15h5" />
          </svg>
          <svg
            v-else
            viewBox="0 0 24 24"
            width="18"
            height="18"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
          >
            <path d="M12 3l7 3v5c0 5-3.2 8.4-7 10-3.8-1.6-7-5-7-10V6l7-3z" />
            <path d="M9 12l2 2 4-4" />
          </svg>
        </span>
        <span class="brand-title">{{ brandingStore.branding.brand_title }}</span>
        <span v-if="brandingStore.branding.brand_subtitle" class="brand-sub">{{ brandingStore.branding.brand_subtitle }}</span>
        <span class="env-badge">{{ appStore.envBadge }}</span>
      </div>

      <div class="header-search" v-if="!isEmbedMode">
        <el-input
          v-model="globalSearchText"
          size="small"
          placeholder="搜索政策 / 台账 / 问答 / 企业…"
          clearable
          :prefix-icon="Search"
          @keyup.enter="handleGlobalSearch"
        />
      </div>

      <div class="header-spacer"></div>

      <div v-if="!isEmbedMode" class="header-theme-switcher" aria-label="界面主题切换">
        <button
          v-for="t in BRAND_THEME_OPTIONS"
          :key="t.key"
          type="button"
          class="theme-pill-btn"
          :class="{ active: brandingStore.effectiveTheme === t.key }"
          :title="`${t.label}（${t.desc}）`"
          @click="switchPersonalTheme(t.key)"
        >
          <span class="theme-swatch-dot" :style="{ backgroundColor: t.swatch }"></span>
          <span>{{ t.shortLabel }}</span>
        </button>
        <button
          v-if="brandingStore.personalTheme !== null"
          type="button"
          class="theme-reset-btn"
          title="恢复跟随平台默认主题"
          @click="switchPersonalTheme(null)"
        >
          默认
        </button>
      </div>

      <button
        type="button"
        class="notif-bell-btn"
        title="消息通知中心"
        @click="notificationStore.openDrawer()"
      >
        <el-icon><Bell /></el-icon>
        <span v-if="notificationStore.unreadCount > 0" class="notif-badge">
          {{ notificationStore.unreadCount > 99 ? '99+' : notificationStore.unreadCount }}
        </span>
      </button>

      <button
        type="button"
        class="active-profile-pill"
        :class="{ empty: !profileStore.activeProfile }"
        title="点击管理或切换当前激活画像"
        @click="router.push('/enterprises')"
      >
        <el-icon class="trigger-icon"><Aim /></el-icon>
        <span v-if="profileStore.activeProfile" class="active-profile-text">
          当前画像：<b>{{ profileStore.activeProfile.name }}</b>
          <span
            class="profile-subject-tag"
            :class="profileStore.activeProfile.subject_type === 'research_team' ? 'is-research' : 'is-enterprise'"
          >
            {{ profileStore.activeProfile.subject_type === 'research_team' ? '科研团队' : '企业' }}
          </span>
        </span>
        <span v-else>未选择激活画像 · 去建档</span>
      </button>

      <div class="tenant-readonly-badge" title="企业数据按租户隔离">
        <el-icon class="trigger-icon"><OfficeBuilding /></el-icon>
        <span class="tenant-text">当前租户：<b>{{ authStore.tenantName }}</b></span>
      </div>

      <el-dropdown v-if="!isEmbedMode" trigger="click" @command="handleUserCommand">
        <div class="user-dropdown-trigger">
          <el-icon class="trigger-icon"><User /></el-icon>
          <span class="user-name">{{ authStore.user?.display_name || authStore.user?.username }}</span>
          <span class="role-tag" :class="authStore.isAdmin ? 'admin' : authStore.isReviewer ? 'reviewer' : 'reader'">
            {{ authStore.roleLabel }}
          </span>
          <span class="caret">▾</span>
        </div>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item disabled>账号：{{ authStore.user?.username }}</el-dropdown-item>
            <el-dropdown-item divided command="model-config">
              <el-icon><Setting /></el-icon>
              <span>个人模型配置</span>
            </el-dropdown-item>
            <el-dropdown-item v-if="authStore.isAdmin" command="settings">
              <el-icon><Setting /></el-icon>
              <span>系统设置</span>
            </el-dropdown-item>
            <el-dropdown-item v-if="authStore.isAdmin" command="audit">
              <el-icon><Search /></el-icon>
              <span>审计日志</span>
            </el-dropdown-item>
            <el-dropdown-item command="change-password">
              <el-icon><Key /></el-icon>
              <span>修改密码</span>
            </el-dropdown-item>
            <el-dropdown-item divided command="logout">退出登录</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </header>

    <div class="app-body">
      <aside v-if="!isEmbedMode" class="app-sidebar">
        <el-menu
          :default-active="activeMenuPath"
          router
          background-color="transparent"
          class="policy-side-menu"
        >
          <div class="menu-group-label">预审工作流</div>
          <el-menu-item index="/overview">
            <el-icon><House /></el-icon>
            <span>工作台</span>
          </el-menu-item>
          <el-menu-item index="/enterprises">
            <el-icon><OfficeBuilding /></el-icon>
            <span>主体画像</span>
          </el-menu-item>
          <el-menu-item index="/policies">
            <el-icon><Collection /></el-icon>
            <span>政策库</span>
          </el-menu-item>
          <el-menu-item index="/matches">
            <el-icon><Aim /></el-icon>
            <span>匹配结果</span>
          </el-menu-item>
          <el-menu-item index="/qa">
            <el-icon><ChatDotRound /></el-icon>
            <span>政策问答</span>
          </el-menu-item>

          <div class="menu-group-label">台账与材料</div>
          <el-menu-item index="/watchlist">
            <el-icon><Star /></el-icon>
            <span>关注台账</span>
          </el-menu-item>
          <el-menu-item index="/calendar">
            <el-icon><Calendar /></el-icon>
            <span>申报日历</span>
          </el-menu-item>
          <el-menu-item index="/handout">
            <el-icon><List /></el-icon>
            <span>一页纸速递</span>
          </el-menu-item>

          <template v-if="authStore.isReviewer">
            <div class="menu-group-label">管理与复核</div>
            <el-menu-item index="/admin/review">
              <el-icon><Search /></el-icon>
              <span>政策复核</span>
            </el-menu-item>
            <el-menu-item v-if="authStore.isAdmin" index="/admin/discovery">
              <el-icon><Compass /></el-icon>
              <span>政策发现</span>
            </el-menu-item>
            <el-menu-item v-if="authStore.isAdmin" index="/admin/usage">
              <el-icon><DataAnalysis /></el-icon>
              <span>用量与成本</span>
            </el-menu-item>
            <el-menu-item v-if="authStore.isAdmin" index="/admin/audit">
              <el-icon><Document /></el-icon>
              <span>审计日志</span>
            </el-menu-item>
            <el-menu-item v-if="authStore.isAdmin" index="/admin/settings">
              <el-icon><Setting /></el-icon>
              <span>系统设置</span>
            </el-menu-item>
          </template>
        </el-menu>
        <div class="sidebar-version" :title="`当前系统版本 v${appStore.appVersion}`">
          v{{ appStore.appVersion }}
        </div>
      </aside>

      <main class="app-main">
        <router-view />
      </main>
    </div>

    <el-dialog
      v-model="modelConfigDialogVisible"
      title="个人模型配置（仅内网）"
      width="620px"
      :close-on-click-modal="false"
      destroy-on-close
    >
      <ModelConfigForm @saved="modelConfigDialogVisible = false" />
    </el-dialog>

    <NotificationDrawer />
    </div>
  </el-config-provider>
</template>

<style scoped>
.app-shell {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  background: var(--bg);
}

.app-header {
  height: 58px;
  background: var(--header-bg, #ffffff);
  border-bottom: 1px solid var(--line);
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  padding: 0 18px;
  gap: 10px;
  position: sticky;
  top: 0;
  z-index: 50;
  box-shadow: var(--shadow-sm);
}

.brand-area {
  display: flex;
  align-items: center;
  gap: 9px;
  cursor: pointer;
  flex-shrink: 0;
  white-space: nowrap;
}

.brand-logo {
  width: 32px;
  height: 32px;
  border-radius: 8px;
  background: linear-gradient(135deg, var(--blue), var(--indigo));
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 15px;
  font-weight: 800;
  color: #fff;
  overflow: hidden;
}

.brand-logo-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  background: #ffffff;
}

.brand-title {
  font-size: 17px;
  font-weight: 800;
  color: var(--navy);
  letter-spacing: -0.2px;
}

.brand-sub {
  font-size: 12px;
  color: var(--mut);
}

.env-badge {
  font-size: 11.5px;
  font-weight: 600;
  background: var(--header-pill-bg);
  color: var(--txt-sec);
  border: 1px solid var(--header-pill-border);
  padding: 2px 9px;
  border-radius: 99px;
  white-space: nowrap;
}

.header-spacer {
  flex: 1;
  min-width: 8px;
}

.header-search {
  width: 210px;
  max-width: 22vw;
  margin-left: 4px;
  flex-shrink: 1;
}

.header-theme-switcher {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 3px;
  border-radius: 8px;
  background: var(--header-pill-bg);
  border: 1px solid var(--header-pill-border);
  white-space: nowrap;
  flex-shrink: 0;
}

.theme-pill-btn,
.theme-reset-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 7px;
  border-radius: 6px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--txt-sec);
  font-size: 11.5px;
  font-weight: 600;
  line-height: 1.3;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color 0.15s, color 0.15s, border-color 0.15s;
}

.theme-pill-btn:hover,
.theme-reset-btn:hover {
  background: var(--blue-soft);
  color: var(--blue);
}

.theme-pill-btn.active {
  background: var(--card);
  color: var(--navy);
  border-color: var(--line);
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.theme-reset-btn {
  color: var(--mut);
  border-left: 1px solid var(--line);
  border-radius: 0 5px 5px 0;
  padding-left: 8px;
}

.theme-swatch-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  border: 1px solid rgba(15, 23, 42, 0.25);
  flex-shrink: 0;
}

.notif-bell-btn {
  position: relative;
  width: 34px;
  height: 34px;
  flex-shrink: 0;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--card);
  color: var(--txt-sec);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 16px;
  cursor: pointer;
}

.notif-bell-btn:hover {
  border-color: var(--blue);
  color: var(--blue);
  background: var(--blue-soft);
}

.notif-badge {
  position: absolute;
  top: -5px;
  right: -6px;
  min-width: 16px;
  height: 16px;
  padding: 0 4px;
  border-radius: 99px;
  background: var(--red);
  color: #ffffff;
  font-size: 10px;
  font-weight: 700;
  line-height: 16px;
  text-align: center;
}

.active-profile-text {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.profile-subject-tag {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 600;
  line-height: 1.4;
}

.profile-subject-tag.is-research {
  background: #dcfce7;
  color: #166534;
}

.profile-subject-tag.is-enterprise {
  background: #dbeafe;
  color: #1e40af;
}

@media (max-width: 1320px) {
  .brand-sub {
    display: none;
  }
  .header-search {
    width: 170px;
  }
}

@media (max-width: 1120px) {
  .header-search {
    width: 140px;
  }
}

.active-profile-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--blue-soft);
  color: var(--blue);
  font-size: 12px;
  white-space: nowrap;
  flex-shrink: 0;
  cursor: pointer;
  transition: all 0.15s;
}

.active-profile-pill:hover {
  border-color: var(--blue);
  background: var(--blue-soft);
}

.active-profile-pill.empty {
  border-color: var(--amber);
  background: var(--amber-soft);
  color: var(--amber);
}

.tenant-readonly-badge,
.user-dropdown-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 8px;
  border: 1px solid var(--header-pill-border);
  background: var(--header-pill-bg);
  color: var(--txt);
  font-size: 12px;
  white-space: nowrap;
  flex-shrink: 0;
}

.tenant-readonly-badge {
  cursor: default;
}

.trigger-icon {
  font-size: 14px;
  color: var(--mut);
}

.user-dropdown-trigger {
  cursor: pointer;
  transition: all 0.15s;
}

.user-dropdown-trigger:hover {
  border-color: var(--blue);
  background: var(--blue-soft);
}

.user-name {
  font-weight: 700;
  color: var(--navy);
}

.role-tag {
  font-size: 11px;
  padding: 1px 8px;
  border-radius: 99px;
  font-weight: 600;
}

.role-tag.admin {
  background: var(--header-pill-bg);
  color: var(--txt-sec);
  border: 1px solid var(--header-pill-border);
}

.role-tag.reviewer {
  background: var(--blue-soft);
  color: var(--indigo);
  border: 1px solid var(--line);
}

.role-tag.reader {
  background: var(--blue-soft);
  color: var(--blue);
}

.caret {
  color: var(--mut);
  font-size: 11px;
}

.app-body {
  display: flex;
  flex: 1;
  min-height: calc(100vh - 58px);
}

.app-sidebar {
  width: 224px;
  position: sticky;
  top: 58px;
  height: calc(100vh - 58px);
  overflow-y: auto;
  background: var(--sb-bg);
  border-right: 1px solid var(--sb-border);
  color: var(--sb-text);
  display: flex;
  flex-direction: column;
  flex-shrink: 0;
  padding: 12px 10px;
}

.policy-side-menu {
  border-right: none !important;
  flex: 1;
}

.sidebar-version {
  margin-top: 8px;
  padding: 6px 12px 2px;
  font-size: 11px;
  color: var(--sb-muted);
  opacity: 0.72;
  letter-spacing: 0.3px;
  user-select: none;
}

.menu-group-label {
  font-size: 11px;
  font-weight: 700;
  color: var(--sb-muted);
  padding: 14px 14px 6px;
  letter-spacing: 0.5px;
}

:deep(.el-menu-item) {
  height: 42px;
  line-height: 42px;
  border-radius: 8px;
  margin-bottom: 4px;
  font-size: 13.5px;
  font-weight: 500;
  color: var(--sb-text-sec);
}

:deep(.el-menu-item .el-icon) {
  font-size: 16px;
  margin-right: 8px;
  color: inherit;
}

:deep(.el-menu-item.is-active) {
  background: var(--sb-active-bg) !important;
  color: var(--sb-active-text) !important;
  font-weight: 700;
  box-shadow: var(--sb-active-shadow);
}

:deep(.el-menu-item:hover) {
  background: var(--sb-hover) !important;
  color: var(--sb-text) !important;
}

.app-main {
  flex: 1;
  min-width: 0;
  width: 100%;
  max-width: 1680px;
  margin: 0 auto;
  padding: 22px 28px;
  overflow-x: hidden;
}

@media (max-width: 1280px) {
  .app-main {
    padding: 16px 20px;
  }
}

.app-shell.is-embed .app-main {
  max-width: none;
  width: 100%;
  padding: 16px 24px;
}

@media print {
  .app-header,
  .header-theme-switcher,
  .app-sidebar,
  .sidebar-version {
    display: none !important;
  }

  .app-shell,
  .app-body,
  .app-main {
    display: block !important;
    min-height: auto !important;
    max-width: none !important;
    width: 100% !important;
    margin: 0 !important;
    padding: 0 !important;
    background: #ffffff !important;
    overflow: visible !important;
  }
}
</style>
