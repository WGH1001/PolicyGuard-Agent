<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { authApi } from '@/api'
import type { AgreementResponse } from '@/api/types'
import { useAppStore, type DemoAccountOption } from '@/stores/app'
import { useAuthStore } from '@/stores/auth'
import { useBrandingStore } from '@/stores/branding'

const router = useRouter()
const route = useRoute()
const authStore = useAuthStore()
const appStore = useAppStore()
const brandingStore = useBrandingStore()

const username = ref<string>('')
const password = ref<string>('')
const captchaId = ref<string>('')
const captchaCode = ref<string>('')
const captchaImage = ref<string>('')
const captchaLoading = ref<boolean>(false)
const agreementAccepted = ref<boolean>(false)
const agreementDialogVisible = ref<boolean>(false)
const agreementData = ref<AgreementResponse | null>(null)
const loading = ref<boolean>(false)
const showFirstUseAlert = ref<boolean>(false)

const captchaRequired = computed(() => brandingStore.branding.captcha_required)
const agreementRequired = computed(() => brandingStore.branding.agreement_required)

const showDemoQuickLogin = computed(
  () => appStore.uiFlags.show_demo_login && appStore.uiFlags.demo_accounts.length > 0,
)

function extractLoginError(err: unknown): string {
  const axiosErr = err as { response?: { data?: { detail?: unknown } }; message?: string }
  const detail = axiosErr?.response?.data?.detail
  if (typeof detail === 'string' && detail.trim()) {
    return detail.trim()
  }
  if (detail && typeof detail === 'object' && 'message' in detail) {
    const msg = (detail as { message?: unknown }).message
    if (typeof msg === 'string' && msg.trim()) return msg.trim()
  }
  return axiosErr?.message || '登录失败，请确认后端服务已启动'
}

async function refreshCaptcha(): Promise<void> {
  if (!captchaRequired.value || captchaLoading.value) return
  captchaLoading.value = true
  try {
    const res = await authApi.getCaptcha()
    captchaId.value = res.captcha_id
    captchaImage.value = res.image_data_url
    captchaCode.value = ''
  } catch (err: unknown) {
    ElMessage.error(extractLoginError(err))
  } finally {
    captchaLoading.value = false
  }
}

async function openAgreementDialog(): Promise<void> {
  agreementDialogVisible.value = true
  if (agreementData.value) return
  try {
    agreementData.value = await authApi.getAgreement()
  } catch {
    ElMessage.error('加载用户协议与隐私条例失败，请稍后重试')
  }
}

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
  if (captchaRequired.value && !captchaCode.value.trim()) {
    ElMessage.warning('请输入图形验证码')
    return
  }
  if (agreementRequired.value && !agreementAccepted.value) {
    ElMessage.warning('请先阅读并勾选同意《用户协议》与《隐私条例》')
    return
  }
  loading.value = true
  try {
    const userInfo = await authStore.login(username.value.trim(), password.value, {
      captcha_id: captchaRequired.value ? captchaId.value : undefined,
      captcha_code: captchaRequired.value ? captchaCode.value.trim() : undefined,
      agreement_accepted: agreementRequired.value ? agreementAccepted.value : undefined,
    })
    const mustChange = Boolean(userInfo.must_change_password ?? authStore.mustChangePassword)
    if (mustChange) {
      showFirstUseAlert.value = true
    }
    ElMessage.success(`欢迎回来，${userInfo.display_name}（当前租户：${authStore.tenantName}）`)
    const redirectPath = (route.query.redirect as string) || '/overview'
    if (/^\/admin\/(settings|discovery|usage|audit)/.test(redirectPath) && userInfo.role !== 'admin') {
      await router.push('/overview')
    } else if (redirectPath.startsWith('/admin/review') && userInfo.role === 'reader') {
      await router.push('/overview')
    } else {
      await router.push(redirectPath)
    }
  } catch (err: unknown) {
    ElMessage.error(extractLoginError(err))
    if (captchaRequired.value) {
      void refreshCaptcha()
    }
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  void appStore.fetchUiConfig()
  await brandingStore.fetchBranding('登录')
  if (captchaRequired.value) {
    void refreshCaptcha()
  }
})
</script>

<template>
  <div class="login-shell">
    <section class="brand-panel">
      <div class="brand-top">
        <div class="brand-mark">
          <img
            v-if="brandingStore.branding.brand_logo_preset === 'custom' && brandingStore.branding.brand_logo_data_url"
            :src="brandingStore.branding.brand_logo_data_url"
            :alt="brandingStore.branding.brand_title"
            class="brand-mark-img"
          />
          <span v-else>{{ brandingStore.branding.brand_title.slice(0, 1) || '策' }}</span>
        </div>
        <div>
          <div class="brand-title">{{ brandingStore.branding.brand_title }} · PolicyGuard</div>
          <div class="brand-sub">{{ brandingStore.branding.brand_subtitle || '企业政策资质预审智能体' }}</div>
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

        <template v-if="captchaRequired">
          <label class="field-label">图形验证码</label>
          <div class="captcha-row">
            <el-input
              v-model="captchaCode"
              class="captcha-input"
              size="large"
              placeholder="请输入 4 位验证码"
              maxlength="6"
              clearable
              @keyup.enter="handleLogin"
            />
            <button
              type="button"
              class="captcha-img-btn"
              title="点击刷新验证码"
              @click="refreshCaptcha"
            >
              <img v-if="captchaImage" :src="captchaImage" alt="图形验证码" class="captcha-img" />
              <span v-else class="captcha-loading">加载中…</span>
            </button>
          </div>
        </template>

        <div v-if="agreementRequired" class="agreement-row">
          <el-checkbox v-model="agreementAccepted">
            我已阅读并同意
          </el-checkbox>
          <button type="button" class="agreement-link" @click="openAgreementDialog">
            《用户协议》与《隐私条例》
          </button>
        </div>

        <button
          class="enter-btn"
          :disabled="loading || !username || !password || (captchaRequired && !captchaCode.trim()) || (agreementRequired && !agreementAccepted)"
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

    <el-dialog
      v-model="agreementDialogVisible"
      :title="agreementData?.title || '用户服务协议与内网隐私保护条例'"
      width="560px"
    >
      <div v-if="agreementData" class="agreement-content">
        <div class="agreement-version">版本：{{ agreementData.version }}</div>
        <div v-for="sec in agreementData.sections" :key="sec.heading" class="agreement-sec">
          <h4>{{ sec.heading }}</h4>
          <p>{{ sec.body }}</p>
        </div>
      </div>
      <div v-else class="agreement-loading">正在加载协议全文…</div>
      <template #footer>
        <el-button @click="agreementDialogVisible = false">关闭</el-button>
        <el-button
          v-if="agreementRequired"
          type="primary"
          @click="agreementAccepted = true; agreementDialogVisible = false"
        >
          同意并关闭
        </el-button>
      </template>
    </el-dialog>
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
  overflow: hidden;
}

.brand-mark-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  background: #ffffff;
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

.captcha-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
}

.captcha-input {
  flex: 1;
}

.captcha-img-btn {
  padding: 0;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  background: #f1f5f9;
  height: 40px;
  width: 128px;
  overflow: hidden;
  cursor: pointer;
  flex-shrink: 0;
}

.captcha-img {
  width: 128px;
  height: 40px;
  display: block;
}

.captcha-loading {
  font-size: 12px;
  color: #64748b;
}

.agreement-row {
  display: flex;
  align-items: center;
  gap: 2px;
  margin-bottom: 10px;
  font-size: 12.5px;
  color: #475569;
  flex-wrap: wrap;
}

.agreement-link {
  border: none;
  background: transparent;
  padding: 0;
  color: #2563eb;
  font-size: 12.5px;
  cursor: pointer;
  text-decoration: underline;
}

.agreement-content {
  max-height: 360px;
  overflow-y: auto;
  padding-right: 6px;
}

.agreement-version {
  font-size: 12px;
  color: #64748b;
  margin-bottom: 10px;
}

.agreement-sec h4 {
  margin: 12px 0 4px;
  font-size: 13.5px;
  color: #0f172a;
}

.agreement-sec p {
  margin: 0;
  font-size: 13px;
  line-height: 1.7;
  color: #334155;
}

.agreement-loading {
  font-size: 13px;
  color: #64748b;
  padding: 16px 0;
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
