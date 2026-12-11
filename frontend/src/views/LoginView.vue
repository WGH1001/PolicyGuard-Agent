<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const route = useRoute()
const authStore = useAuthStore()

const username = ref<string>('')
const password = ref<string>('')
const loading = ref<boolean>(false)
const showFirstUseAlert = ref<boolean>(false)

function goToChangePassword(): void {
  router.push('/change-password')
}

async function handleLogin(): Promise<void> {
  if (loading.value) return
  if (!username.value.trim()) {
    ElMessage.warning('请输入用户名')
    return
  }
  if (!password.value) {
    ElMessage.warning('请输入密码')
    return
  }
  loading.value = true
  try {
    const userInfo = await authStore.login(username.value.trim(), password.value)
    const mustChange = Boolean(userInfo.must_change_password ?? authStore.mustChangePassword)
    if (mustChange) {
      showFirstUseAlert.value = true
    }
    ElMessage.success(`欢迎回来，${userInfo.display_name}（当前租户：${authStore.tenantName}）`)
    const redirectPath = (route.query.redirect as string) || '/overview'
    if (redirectPath.startsWith('/admin/settings') && userInfo.role !== 'admin') {
      await router.push('/overview')
    } else if (redirectPath.startsWith('/admin/review') && userInfo.role === 'reader') {
      await router.push('/overview')
    } else {
      await router.push(redirectPath)
    }
  } catch (err: unknown) {
    const axiosErr = err as { response?: { data?: { detail?: string } }; message?: string }
    const detail =
      axiosErr?.response?.data?.detail ||
      axiosErr?.message ||
      '登录失败，请确认后端服务已启动'
    ElMessage.error(detail)
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-backdrop">
    <div class="login-card" v-loading="loading" element-loading-text="正在校验账号密码并签发安全令牌…">
      <el-alert
        v-if="showFirstUseAlert"
        type="warning"
        show-icon
        :closable="false"
        class="first-use-alert"
      >
        <template #title>
          <div class="alert-inline">
            <span>首次使用请设置密码</span>
            <el-button type="warning" size="small" link @click="goToChangePassword">
              去设置 →
            </el-button>
          </div>
        </template>
      </el-alert>

      <div class="login-logo">策</div>
      <h1>策衡</h1>
      <div class="ver-pill">企业政策资质预审助手 · C0 基座</div>

      <div class="sec-label">登录凭证</div>
      <el-input
        v-model="username"
        class="form-input"
        size="large"
        placeholder="请输入用户名"
        clearable
        @keyup.enter="handleLogin"
      />
      <el-input
        v-model="password"
        class="form-input"
        size="large"
        type="password"
        placeholder="请输入密码"
        show-password
        @keyup.enter="handleLogin"
      />

      <button
        class="enter-btn"
        :disabled="loading || !username || !password"
        @click="handleLogin"
      >
        {{ loading ? '正在进入系统…' : '登 录' }}
      </button>

      <div class="login-hint">
        仅限公司内网使用 · 企业数据按租户隔离 · 全程审计留痕
      </div>
    </div>
  </div>
</template>

<style scoped>
.login-backdrop {
  position: fixed;
  inset: 0;
  background: radial-gradient(circle at 20% 20%, #1e3a8a 0%, #0f172a 60%, #020617 100%);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 200;
  padding: 20px;
}

.login-card {
  background: rgba(255, 255, 255, 0.98);
  border-radius: 20px;
  padding: 34px 46px;
  width: 460px;
  max-width: 100%;
  box-shadow: var(--shadow-lg);
  text-align: center;
  border: 1px solid rgba(255, 255, 255, 0.2);
}

.first-use-alert {
  margin-bottom: 14px;
  text-align: left;
}

.alert-inline {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
}

.login-logo {
  width: 54px;
  height: 54px;
  margin: 4px auto 12px;
  border-radius: 16px;
  background: linear-gradient(135deg, var(--blue), var(--indigo));
  color: #fff;
  font-size: 24px;
  font-weight: 800;
  display: flex;
  align-items: center;
  justify-content: center;
}

.login-card h1 {
  margin: 0;
  font-size: 24px;
  color: var(--navy);
  letter-spacing: 2px;
}

.ver-pill {
  display: inline-block;
  margin: 8px 0 24px;
  padding: 3px 12px;
  border-radius: 99px;
  background: #eff6ff;
  color: #1d4ed8;
  font-size: 12px;
  font-weight: 600;
}

.sec-label {
  margin: 12px 0 8px;
  text-align: left;
  font-size: 12.5px;
  font-weight: 700;
  color: #475569;
}

.form-input {
  margin-bottom: 12px;
}

.enter-btn {
  width: 100%;
  height: 44px;
  margin-top: 8px;
  border: none;
  border-radius: 10px;
  background: linear-gradient(135deg, var(--blue), var(--indigo));
  color: #fff;
  font-size: 15px;
  font-weight: 700;
  letter-spacing: 2px;
  cursor: pointer;
  transition: all 0.15s;
}

.enter-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.enter-btn:not(:disabled):hover {
  box-shadow: 0 8px 20px rgba(37, 99, 235, 0.35);
}

.login-hint {
  margin-top: 18px;
  font-size: 11.5px;
  color: #94a3b8;
  line-height: 1.6;
}
</style>
