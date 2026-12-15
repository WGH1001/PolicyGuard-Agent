<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { useAppStore, type DemoAccountOption } from '@/stores/app'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const route = useRoute()
const authStore = useAuthStore()
const appStore = useAppStore()

const username = ref<string>('')
const password = ref<string>('')
const loading = ref<boolean>(false)
const showFirstUseAlert = ref<boolean>(false)

const showDemoQuickLogin = computed(
  () => appStore.uiFlags.show_demo_login && appStore.uiFlags.demo_accounts.length > 0,
)

const HIGHLIGHTS = [
  {
    title: '确定性匹配打分',
    desc: '三级硬过滤与定点 Decimal 权重分档，绝不把可算逻辑交给大模型。',
  },
  {
    title: '条款三联逐字核验',
    desc: '引文必须逐字等于原文切片且字节摘要未变，未过闸门一律转人工复核。',
  },
  {
    title: '预检自评不作裁决',
    desc: '只汇总「否 / 不确定」缺项，无依据必拒答，不承诺申报结果。',
  },
  {
    title: '全内网私有化部署',
    desc: '仅调用公司内网模型网关，敏感材料不采集，客户数据不出内网。',
  },
]

function fillDemoAccount(acc: DemoAccountOption): void {
  username.value = acc.username
  password.value = acc.password
}

function goToChangePassword(): void {
  void router.push('/change-password')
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

onMounted(() => {
  void appStore.fetchUiConfig()
})
</script>

<template>
  <div class="login-shell">
    <section class="brand-panel">
      <div class="brand-top">
        <div class="brand-mark">策</div>
        <div>
          <div class="brand-title">策衡 · PolicyGuard</div>
          <div class="brand-sub">企业政策资质预审智能体</div>
        </div>
      </div>

      <h1 class="hero-headline">
        每一条匹配与解读，<br />都能回溯到官方原文。
      </h1>
      <p class="hero-desc">
        面向政企申报服务与企业合规团队的轻量预审工作台：企业画像 → 确定性匹配 → 五段解读与自评 → 可溯源问答 → 台账日历 → 一页纸 A4 速递。
      </p>

      <div class="highlight-grid">
        <div v-for="item in HIGHLIGHTS" :key="item.title" class="hl-card">
          <div class="hl-title">{{ item.title }}</div>
          <div class="hl-desc">{{ item.desc }}</div>
        </div>
      </div>

      <div class="brand-footer">
        {{ appStore.envBadge }} · 数据不出内网 · 全程审计留痕
      </div>
    </section>

    <section class="form-panel">
      <div class="form-card" v-loading="loading" element-loading-text="正在校验账号密码并签发安全令牌…">
        <el-alert
          v-if="showFirstUseAlert"
          type="warning"
          show-icon
          :closable="false"
          class="first-use-alert"
        >
          <template #title>
            <div class="alert-inline">
              <span>首次使用请设置新密码</span>
              <el-button type="warning" size="small" link @click="goToChangePassword">
                去设置 →
              </el-button>
            </div>
          </template>
        </el-alert>

        <div class="form-head">
          <h2>账号登录</h2>
          <p>请使用租户分配的账号密码进入工作台</p>
        </div>

        <label class="field-label">用户名</label>
        <el-input
          v-model="username"
          class="form-input"
          size="large"
          placeholder="请输入用户名"
          clearable
          @keyup.enter="handleLogin"
        />

        <label class="field-label">密码</label>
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
          {{ loading ? '正在进入系统…' : '登 录 工 作 台' }}
        </button>

        <div v-if="showDemoQuickLogin" class="demo-box">
          <div class="demo-title">本地演示快捷填充</div>
          <div class="demo-pills">
            <button
              v-for="acc in appStore.uiFlags.demo_accounts"
              :key="acc.username"
              type="button"
              class="demo-pill"
              @click="fillDemoAccount(acc)"
            >
              {{ acc.role_label }}（{{ acc.username }}）
            </button>
          </div>
        </div>

        <div class="login-hint">
          仅限公司内网授权使用 · 政策库全局共享 · 企业画像 / 台账 / 问答按租户严格隔离
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.login-shell {
  position: fixed;
  inset: 0;
  display: grid;
  grid-template-columns: 1.15fr 0.85fr;
  background: #f8fafc;
  z-index: 200;
  overflow-y: auto;
}

.brand-panel {
  background: linear-gradient(155deg, #0f172a 0%, #1e3a8a 60%, #1d4ed8 100%);
  color: #f8fafc;
  padding: 52px 58px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 28px;
}

.brand-top {
  display: flex;
  align-items: center;
  gap: 12px;
}

.brand-mark {
  width: 44px;
  height: 44px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.16);
  border: 1px solid rgba(255, 255, 255, 0.3);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 21px;
  font-weight: 800;
}

.brand-title {
  font-size: 19px;
  font-weight: 800;
  letter-spacing: 0.4px;
}

.brand-sub {
  font-size: 12.5px;
  color: #bfdbfe;
  margin-top: 2px;
}

.hero-headline {
  margin: 0;
  font-size: 32px;
  line-height: 1.35;
  font-weight: 800;
  letter-spacing: -0.4px;
}

.hero-desc {
  margin: 12px 0 0;
  font-size: 14px;
  line-height: 1.75;
  color: #dbeafe;
  max-width: 560px;
}

.highlight-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}

.hl-card {
  background: rgba(255, 255, 255, 0.08);
  border: 1px solid rgba(255, 255, 255, 0.16);
  border-radius: 12px;
  padding: 14px 16px;
}

.hl-title {
  font-size: 13.5px;
  font-weight: 700;
  color: #ffffff;
}

.hl-desc {
  margin-top: 5px;
  font-size: 12px;
  line-height: 1.6;
  color: #cbd5e1;
}

.brand-footer {
  font-size: 12px;
  color: #93c5fd;
}

.form-panel {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 36px 40px;
  background: #f8fafc;
}

.form-card {
  width: 100%;
  max-width: 410px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 18px;
  padding: 34px 36px;
  box-shadow: 0 12px 32px rgba(15, 23, 42, 0.06);
}

.first-use-alert {
  margin-bottom: 16px;
}

.alert-inline {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
}

.form-head h2 {
  margin: 0;
  font-size: 22px;
  color: #0f172a;
}

.form-head p {
  margin: 6px 0 20px;
  font-size: 13px;
  color: #64748b;
}

.field-label {
  display: block;
  margin-bottom: 6px;
  font-size: 12.5px;
  font-weight: 600;
  color: #334155;
}

.form-input {
  margin-bottom: 14px;
}

.enter-btn {
  width: 100%;
  height: 44px;
  margin-top: 6px;
  border: none;
  border-radius: 10px;
  background: linear-gradient(135deg, #2563eb, #4338ca);
  color: #fff;
  font-size: 15px;
  font-weight: 700;
  letter-spacing: 1.5px;
  cursor: pointer;
  transition: all 0.15s;
}

.enter-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.enter-btn:not(:disabled):hover {
  box-shadow: 0 8px 20px rgba(37, 99, 235, 0.32);
}

.demo-box {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px dashed #e2e8f0;
}

.demo-title {
  font-size: 12px;
  color: #64748b;
  margin-bottom: 8px;
}

.demo-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.demo-pill {
  padding: 5px 10px;
  border-radius: 99px;
  border: 1px solid #bfdbfe;
  background: #eff6ff;
  color: #1d4ed8;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.demo-pill:hover {
  background: #dbeafe;
}

.login-hint {
  margin-top: 18px;
  font-size: 11.5px;
  color: #94a3b8;
  line-height: 1.6;
  text-align: center;
}

@media (max-width: 960px) {
  .login-shell {
    grid-template-columns: 1fr;
  }

  .brand-panel {
    padding: 32px 28px;
  }

  .highlight-grid {
    grid-template-columns: 1fr;
  }
}
</style>
