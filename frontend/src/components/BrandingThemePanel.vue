<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { platformApi } from '@/api'
import type { BrandLogoPreset, BrandTheme } from '@/api/types'
import { useBrandingStore } from '@/stores/branding'

const route = useRoute()
const brandingStore = useBrandingStore()

const loadingBranding = ref(false)
const savingBranding = ref(false)
const uploadingLogo = ref(false)
const loadingPolicy = ref(false)
const savingPolicy = ref(false)
const fileInputRef = ref<HTMLInputElement | null>(null)

const brandForm = reactive<{
  brand_title: string
  brand_subtitle: string
  brand_logo_preset: BrandLogoPreset
  brand_theme: BrandTheme
}>({
  brand_title: '策衡',
  brand_subtitle: '企业政策资质预审',
  brand_logo_preset: 'shield',
  brand_theme: 'light',
})

const policyForm = reactive<{
  password_min_length: number
  password_require_upper: boolean
  password_require_lower: boolean
  password_require_digit: boolean
  password_require_special: boolean
  captcha_mode: 'env' | 'on' | 'off'
  agreement_mode: 'env' | 'on' | 'off'
}>({
  password_min_length: 8,
  password_require_upper: false,
  password_require_lower: false,
  password_require_digit: false,
  password_require_special: false,
  captcha_mode: 'env',
  agreement_mode: 'env',
})

const effectiveCaptcha = ref(false)
const effectiveAgreement = ref(false)
const policyHint = ref('长度至少 8 位')

const PRESET_OPTIONS: Array<{ value: BrandLogoPreset; label: string; desc: string }> = [
  { value: 'shield', label: '法盾', desc: '稳重盾徽' },
  { value: 'compass', label: '罗盘', desc: '政策导航' },
  { value: 'seal', label: '方印', desc: '政务印章' },
]

const THEME_OPTIONS: Array<{ value: BrandTheme; label: string; swatch: string; desc: string }> = [
  { value: 'light', label: '默认浅色', swatch: '#2563eb', desc: '清爽企业工作台' },
  { value: 'slate', label: '石板灰蓝', swatch: '#2f5d80', desc: '高对比政务办公' },
  { value: 'navy', label: '深蓝指挥台', swatch: '#0f1d33', desc: '低眩光深色屏显' },
]

function extractErrorMessage(err: unknown, fallback: string): string {
  const axiosErr = err as {
    response?: { data?: { detail?: unknown } }
    message?: string
  }
  const detail = axiosErr?.response?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail.trim()
  if (detail && typeof detail === 'object' && 'message' in detail) {
    const msg = (detail as { message?: unknown }).message
    if (typeof msg === 'string' && msg.trim()) return msg.trim()
  }
  return axiosErr?.message || fallback
}

function boolToMode(val: boolean | null): 'env' | 'on' | 'off' {
  if (val === true) return 'on'
  if (val === false) return 'off'
  return 'env'
}

function modeToBool(mode: 'env' | 'on' | 'off'): boolean | null {
  if (mode === 'on') return true
  if (mode === 'off') return false
  return null
}

function currentPageTitle(): string | undefined {
  return typeof route.meta.title === 'string' ? route.meta.title : undefined
}

async function loadAll(): Promise<void> {
  loadingBranding.value = true
  loadingPolicy.value = true
  try {
    const b = await brandingStore.fetchBranding(currentPageTitle())
    brandForm.brand_title = b.brand_title
    brandForm.brand_subtitle = b.brand_subtitle
    brandForm.brand_logo_preset = b.brand_logo_preset
    brandForm.brand_theme = b.brand_theme
  } finally {
    loadingBranding.value = false
  }
  try {
    const p = await platformApi.getSecurityPolicy()
    policyForm.password_min_length = p.password_min_length
    policyForm.password_require_upper = p.password_require_upper
    policyForm.password_require_lower = p.password_require_lower
    policyForm.password_require_digit = p.password_require_digit
    policyForm.password_require_special = p.password_require_special
    policyForm.captcha_mode = boolToMode(p.login_captcha_required)
    policyForm.agreement_mode = boolToMode(p.login_agreement_required)
    effectiveCaptcha.value = p.effective_captcha_required
    effectiveAgreement.value = p.effective_agreement_required
    policyHint.value = p.password_policy_hint
  } catch (err: unknown) {
    ElMessage.error(extractErrorMessage(err, '读取安全策略失败'))
  } finally {
    loadingPolicy.value = false
  }
}

async function saveBranding(): Promise<void> {
  const title = brandForm.brand_title.trim()
  if (!title) {
    ElMessage.warning('平台主标题不能为空')
    return
  }
  savingBranding.value = true
  try {
    const updated = await platformApi.updateBranding({
      brand_title: title,
      brand_subtitle: brandForm.brand_subtitle.trim(),
      brand_logo_preset: brandForm.brand_logo_preset,
      brand_theme: brandForm.brand_theme,
    })
    brandingStore.setBranding(updated, currentPageTitle())
    ElMessage.success('品牌标识与平台默认主题已保存')
  } catch (err: unknown) {
    ElMessage.error(extractErrorMessage(err, '保存品牌配置失败'))
  } finally {
    savingBranding.value = false
  }
}

function triggerLogoPick(): void {
  fileInputRef.value?.click()
}

async function handleLogoChange(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  if (file.name.toLowerCase().endsWith('.svg') || file.type === 'image/svg+xml') {
    ElMessage.error('禁止上传 SVG 文件，请选择 PNG、JPEG 或 WebP 图片')
    return
  }
  if (file.size > 512 * 1024) {
    ElMessage.error('Logo 图片大小不能超过 512 KB')
    return
  }
  uploadingLogo.value = true
  try {
    const updated = await platformApi.uploadLogo(file)
    brandingStore.setBranding(updated, currentPageTitle())
    brandForm.brand_logo_preset = updated.brand_logo_preset
    ElMessage.success('自定义 Logo 上传成功')
  } catch (err: unknown) {
    ElMessage.error(extractErrorMessage(err, '上传 Logo 失败'))
  } finally {
    uploadingLogo.value = false
  }
}

async function clearCustomLogo(): Promise<void> {
  savingBranding.value = true
  try {
    const updated = await platformApi.updateBranding({
      brand_title: brandForm.brand_title.trim() || '策衡',
      brand_subtitle: brandForm.brand_subtitle.trim(),
      brand_logo_preset: 'shield',
      brand_theme: brandForm.brand_theme,
      clear_logo: true,
    })
    brandingStore.setBranding(updated, currentPageTitle())
    brandForm.brand_logo_preset = updated.brand_logo_preset
    ElMessage.success('已清除自定义 Logo 并恢复预设图标')
  } catch (err: unknown) {
    ElMessage.error(extractErrorMessage(err, '清除 Logo 失败'))
  } finally {
    savingBranding.value = false
  }
}

async function saveSecurityPolicy(): Promise<void> {
  savingPolicy.value = true
  try {
    const saved = await platformApi.updateSecurityPolicy({
      password_min_length: policyForm.password_min_length,
      password_require_upper: policyForm.password_require_upper,
      password_require_lower: policyForm.password_require_lower,
      password_require_digit: policyForm.password_require_digit,
      password_require_special: policyForm.password_require_special,
      login_captcha_required: modeToBool(policyForm.captcha_mode),
      login_agreement_required: modeToBool(policyForm.agreement_mode),
    })
    effectiveCaptcha.value = saved.effective_captcha_required
    effectiveAgreement.value = saved.effective_agreement_required
    policyHint.value = saved.password_policy_hint
    await brandingStore.fetchBranding(currentPageTitle())
    ElMessage.success('登录安全与密码复杂度策略已更新')
  } catch (err: unknown) {
    ElMessage.error(extractErrorMessage(err, '保存安全策略失败'))
  } finally {
    savingPolicy.value = false
  }
}

function previewPersonalTheme(theme: BrandTheme | null): void {
  brandingStore.setPersonalTheme(theme, currentPageTitle())
  ElMessage.success(theme ? '已切换本地预览主题' : '已恢复跟随平台默认主题')
}

onMounted(() => {
  void loadAll()
})
</script>

<template>
  <div class="branding-panel">
    <section class="panel-card" v-loading="loadingBranding">
      <div class="panel-head">
        <div>
          <h3>品牌标识与界面主题</h3>
          <p>配置全局主副标题、安全 Logo 与默认主题，变更后顶栏与登录页实时同步。</p>
        </div>
        <div class="personal-preview">
          <span class="mini-label">本机预览：</span>
          <el-button
            size="small"
            :type="brandingStore.personalTheme === null ? 'primary' : 'default'"
            plain
            @click="previewPersonalTheme(null)"
          >
            跟随平台
          </el-button>
          <el-button
            v-for="t in THEME_OPTIONS"
            :key="t.value"
            size="small"
            :type="brandingStore.personalTheme === t.value ? 'primary' : 'default'"
            plain
            @click="previewPersonalTheme(t.value)"
          >
            {{ t.label }}
          </el-button>
        </div>
      </div>

      <el-form label-width="115px" class="panel-form">
        <el-form-item label="平台主标题" required>
          <el-input v-model="brandForm.brand_title" maxlength="64" show-word-limit style="max-width: 360px" />
        </el-form-item>

        <el-form-item label="平台副标题">
          <el-input v-model="brandForm.brand_subtitle" maxlength="128" show-word-limit style="max-width: 460px" />
        </el-form-item>

        <el-form-item label="预设安全图标">
          <div class="preset-row">
            <button
              v-for="item in PRESET_OPTIONS"
              :key="item.value"
              type="button"
              class="preset-card"
              :class="{ active: brandForm.brand_logo_preset === item.value }"
              @click="brandForm.brand_logo_preset = item.value"
            >
              <span class="preset-name">{{ item.label }}</span>
              <span class="preset-desc">{{ item.desc }}</span>
            </button>
            <button
              v-if="brandingStore.branding.brand_logo_data_url"
              type="button"
              class="preset-card"
              :class="{ active: brandForm.brand_logo_preset === 'custom' }"
              @click="brandForm.brand_logo_preset = 'custom'"
            >
              <img :src="brandingStore.branding.brand_logo_data_url" alt="自定义Logo" class="custom-thumb" />
              <span class="preset-desc">自定义图片</span>
            </button>
          </div>
        </el-form-item>

        <el-form-item label="上传自定义Logo">
          <div class="upload-row">
            <input
              ref="fileInputRef"
              type="file"
              accept="image/png,image/jpeg,image/webp"
              class="hidden-file-input"
              @change="handleLogoChange"
            />
            <el-button :loading="uploadingLogo" @click="triggerLogoPick">选择 PNG/JPEG/WebP 图片</el-button>
            <el-button
              v-if="brandingStore.branding.brand_logo_data_url"
              type="danger"
              plain
              @click="clearCustomLogo"
            >
              清除自定义图片
            </el-button>
            <span class="upload-hint">≤ 512 KB，严禁上传 SVG；服务端校验像素并重编码为 PNG。</span>
          </div>
        </el-form-item>

        <el-form-item label="平台默认主题">
          <div class="theme-row">
            <button
              v-for="t in THEME_OPTIONS"
              :key="t.value"
              type="button"
              class="theme-card"
              :class="{ active: brandForm.brand_theme === t.value }"
              @click="brandForm.brand_theme = t.value"
            >
              <span class="theme-swatch" :style="{ background: t.swatch }"></span>
              <span>
                <strong>{{ t.label }}</strong>
                <small>{{ t.desc }}</small>
              </span>
            </button>
          </div>
        </el-form-item>

        <el-form-item>
          <el-button type="primary" :loading="savingBranding" @click="saveBranding">保存品牌与主题</el-button>
          <span class="print-note">注：A4 一页纸打印自动重置为白底黑字浅色排版，不受深色主题影响。</span>
        </el-form-item>
      </el-form>
    </section>

    <section class="panel-card" v-loading="loadingPolicy">
      <div class="panel-head">
        <div>
          <h3>登录安全与密码复杂度策略</h3>
          <p>统一约束建号、管理员重置密码与用户自助改密；当前生效：{{ policyHint }}</p>
        </div>
        <div class="status-pills">
          <el-tag :type="effectiveCaptcha ? 'success' : 'info'" size="small" effect="plain">
            验证码：{{ effectiveCaptcha ? '强制开启' : '未开启' }}
          </el-tag>
          <el-tag :type="effectiveAgreement ? 'success' : 'info'" size="small" effect="plain">
            协议勾选：{{ effectiveAgreement ? '强制开启' : '未开启' }}
          </el-tag>
        </div>
      </div>

      <el-form label-width="130px" class="panel-form">
        <el-form-item label="密码最小长度">
          <el-input-number v-model="policyForm.password_min_length" :min="8" :max="32" />
          <span class="inline-hint">允许范围 8–32 位，默认 8 位。</span>
        </el-form-item>

        <el-form-item label="字符组合要求">
          <div class="checkbox-row">
            <el-checkbox v-model="policyForm.password_require_upper">大写字母</el-checkbox>
            <el-checkbox v-model="policyForm.password_require_lower">小写字母</el-checkbox>
            <el-checkbox v-model="policyForm.password_require_digit">数字</el-checkbox>
            <el-checkbox v-model="policyForm.password_require_special">特殊字符</el-checkbox>
          </div>
        </el-form-item>

        <el-form-item label="登录图形验证码">
          <el-radio-group v-model="policyForm.captcha_mode">
            <el-radio-button value="env">跟随环境变量</el-radio-button>
            <el-radio-button value="on">强制开启</el-radio-button>
            <el-radio-button value="off">强制关闭</el-radio-button>
          </el-radio-group>
        </el-form-item>

        <el-form-item label="用户协议勾选">
          <el-radio-group v-model="policyForm.agreement_mode">
            <el-radio-button value="env">跟随环境变量</el-radio-button>
            <el-radio-button value="on">强制开启</el-radio-button>
            <el-radio-button value="off">强制关闭</el-radio-button>
          </el-radio-group>
        </el-form-item>

        <el-form-item>
          <el-button type="primary" :loading="savingPolicy" @click="saveSecurityPolicy">保存安全策略</el-button>
        </el-form-item>
      </el-form>
    </section>
  </div>
</template>

<style scoped>
.branding-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.panel-card {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 18px 20px;
}

.panel-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
  border-bottom: 1px solid var(--line);
  padding-bottom: 12px;
  margin-bottom: 16px;
}

.panel-head h3 {
  margin: 0;
  font-size: 15px;
  color: var(--navy);
}

.panel-head p {
  margin: 4px 0 0;
  font-size: 12.5px;
  color: var(--mut);
}

.personal-preview,
.status-pills {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.mini-label {
  font-size: 12px;
  color: var(--mut);
}

.panel-form {
  max-width: 780px;
}

.preset-row,
.theme-row {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

.preset-card,
.theme-card {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 8px 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--card);
  color: var(--txt);
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.preset-card.active,
.theme-card.active {
  border-color: var(--blue);
  background: var(--blue-soft);
}

.preset-name {
  font-weight: 700;
  font-size: 13px;
}

.preset-desc,
.theme-card small {
  font-size: 11.5px;
  color: var(--mut);
  display: block;
}

.custom-thumb {
  width: 24px;
  height: 24px;
  object-fit: contain;
  border-radius: 4px;
}

.theme-swatch {
  width: 22px;
  height: 22px;
  border-radius: 6px;
  border: 1px solid rgba(15, 23, 42, 0.18);
  flex-shrink: 0;
}

.upload-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.hidden-file-input {
  display: none;
}

.upload-hint,
.inline-hint,
.print-note {
  font-size: 12px;
  color: var(--mut);
  margin-left: 8px;
}

.checkbox-row {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
}
</style>
