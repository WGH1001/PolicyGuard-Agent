import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

import LoginView from '@/views/LoginView.vue'
import OverviewView from '@/views/OverviewView.vue'
import EnterprisesView from '@/views/EnterprisesView.vue'
import PoliciesView from '@/views/PoliciesView.vue'
import PolicyDetailView from '@/views/PolicyDetailView.vue'
import MatchesView from '@/views/MatchesView.vue'
import QaView from '@/views/QaView.vue'
import WatchlistView from '@/views/WatchlistView.vue'
import CalendarView from '@/views/CalendarView.vue'
import HandoutView from '@/views/HandoutView.vue'
import AdminReviewView from '@/views/AdminReviewView.vue'
import AdminDiscoveryView from '@/views/AdminDiscoveryView.vue'
import AdminUsageView from '@/views/AdminUsageView.vue'
import AuditLogView from '@/views/AuditLogView.vue'
import AdminSettingsView from '@/views/AdminSettingsView.vue'
import ChangePasswordView from '@/views/ChangePasswordView.vue'
import SearchView from '@/views/SearchView.vue'

const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: LoginView,
    meta: { public: true, title: '登录' },
  },
  {
    path: '/',
    redirect: '/overview',
  },
  {
    path: '/overview',
    name: 'overview',
    component: OverviewView,
    meta: { title: '工作台' },
  },
  {
    path: '/enterprises',
    name: 'enterprises',
    component: EnterprisesView,
    meta: { title: '主体画像' },
  },
  {
    path: '/policies',
    name: 'policies',
    component: PoliciesView,
    meta: { title: '政策库' },
  },
  {
    path: '/policies/:id',
    name: 'policy-detail',
    component: PolicyDetailView,
    meta: { title: '政策详情' },
  },
  {
    path: '/matches',
    name: 'matches',
    component: MatchesView,
    meta: { title: '匹配结果' },
  },
  {
    path: '/qa',
    name: 'qa',
    component: QaView,
    meta: { title: '政策问答' },
  },
  {
    path: '/watchlist',
    name: 'watchlist',
    component: WatchlistView,
    meta: { title: '关注台账' },
  },
  {
    path: '/calendar',
    name: 'calendar',
    component: CalendarView,
    meta: { title: '申报日历' },
  },
  {
    path: '/handout',
    name: 'handout',
    component: HandoutView,
    meta: { title: '一页纸速递' },
  },
  {
    path: '/search',
    name: 'search',
    component: SearchView,
    meta: { title: '全站检索' },
  },
  {
    path: '/admin/review',
    name: 'admin-review',
    component: AdminReviewView,
    meta: { title: '政策复核', requiresReviewer: true },
  },
  {
    path: '/admin/discovery',
    name: 'admin-discovery',
    component: AdminDiscoveryView,
    meta: { title: '政策发现', requiresAdmin: true },
  },
  {
    path: '/admin/usage',
    name: 'admin-usage',
    component: AdminUsageView,
    meta: { title: '用量与成本', requiresAdmin: true },
  },
  {
    path: '/admin/audit',
    name: 'admin-audit',
    component: AuditLogView,
    meta: { title: '审计日志', requiresAdmin: true },
  },
  {
    path: '/admin/settings',
    name: 'admin-settings',
    component: AdminSettingsView,
    meta: { title: '系统设置', requiresAdmin: true },
  },
  {
    path: '/change-password',
    name: 'change-password',
    component: ChangePasswordView,
    meta: { title: '修改密码' },
  },
  {
    path: '/:pathMatch(.*)*',
    redirect: '/overview',
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.beforeEach((to) => {
  const authStore = useAuthStore()

  // SSO 回跳：写入 token 后清掉 URL 参数
  if ('sso_token' in to.query) {
    const rawSsoToken = typeof to.query.sso_token === 'string' ? to.query.sso_token : ''
    const cleanedQuery = { ...to.query }
    delete cleanedQuery.sso_token

    if (rawSsoToken && authStore.applySsoToken(rawSsoToken)) {
      return { path: '/overview', query: cleanedQuery, replace: true }
    }
    ElMessage.warning('SSO 登录凭据无效或已过期，请重新登录')
    return { path: '/login', query: cleanedQuery, replace: true }
  }

  if (to.path === '/login') {
    if (authStore.isAuthenticated) {
      return { path: '/overview' }
    }
    return true
  }

  if (to.meta.public) {
    return true
  }

  if (!authStore.isAuthenticated) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }

  if (to.meta.requiresAdmin && authStore.user?.role !== 'admin') {
    ElMessage.warning(`${to.meta.title || '该模块'}仅限系统管理员访问`)
    return { path: '/overview' }
  }

  if (to.meta.requiresReviewer && !authStore.isReviewer) {
    ElMessage.warning(`${to.meta.title || '该模块'}仅限审核用户或系统管理员访问`)
    return { path: '/overview' }
  }

  if (to.path === '/admin/settings') {
    const legacyTab = typeof to.query.tab === 'string' ? to.query.tab : ''
    if (legacyTab === 'sources') return { path: '/admin/discovery', replace: true }
    if (legacyTab === 'usage') return { path: '/admin/usage', replace: true }
    if (legacyTab === 'audit') return { path: '/admin/audit', replace: true }
  }

  return true
})

router.afterEach((to) => {
  if (typeof document !== 'undefined') {
    const title = typeof to.meta?.title === 'string' ? to.meta.title.trim() : ''
    document.title = title ? `${title} · 策衡` : '策衡 · 政策资质预审'
  }
})

export default router
