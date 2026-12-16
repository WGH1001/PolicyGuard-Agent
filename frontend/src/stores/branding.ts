import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { platformApi } from '@/api'
import type { BrandTheme, PasswordPolicySummary, PlatformBranding } from '@/api/types'

const PERSONAL_THEME_KEY = 'policyguard_personal_theme'

export interface BrandThemeOption {
  key: BrandTheme
  label: string
  shortLabel: string
  swatch: string
  desc: string
}

export const BRAND_THEME_OPTIONS: BrandThemeOption[] = [
  { key: 'light', label: '工业浅岩灰', shortLabel: '浅岩', swatch: '#e2e8f0', desc: '冷调浅灰工作台' },
  { key: 'slate', label: '暖砂燕麦灰', shortLabel: '暖砂', swatch: '#efece6', desc: '低饱和暖纸护眼' },
  { key: 'navy', label: '深蓝指挥台', shortLabel: '深蓝', swatch: '#091324', desc: '低眩光深色屏显' },
]

export const DEFAULT_PASSWORD_POLICY: PasswordPolicySummary = {
  min_length: 8,
  require_upper: false,
  require_lower: false,
  require_digit: false,
  require_special: false,
  hint: '长度至少 8 位',
}

export const DEFAULT_BRANDING: PlatformBranding = {
  brand_title: '策衡',
  brand_subtitle: '企业政策资质预审',
  brand_logo_preset: 'shield',
  brand_logo_data_url: null,
  brand_theme: 'light',
  captcha_required: false,
  agreement_required: false,
  agreement_version: '2026.12.v1',
  password_policy: DEFAULT_PASSWORD_POLICY,
}

function isBrandTheme(value: unknown): value is BrandTheme {
  return value === 'light' || value === 'slate' || value === 'navy'
}

function readPersonalTheme(): BrandTheme | null {
  try {
    const raw = localStorage.getItem(PERSONAL_THEME_KEY)
    return isBrandTheme(raw) ? raw : null
  } catch {
    return null
  }
}

export function validatePasswordLocal(
  rawPassword: string,
  policy: PasswordPolicySummary = DEFAULT_PASSWORD_POLICY,
): string | null {
  const pw = rawPassword.trim()
  if (!pw) return '密码不能为空'
  const issues: string[] = []
  if (pw.length < policy.min_length) {
    issues.push(`长度不能少于 ${policy.min_length} 位`)
  }
  if (policy.require_upper && !/[A-Z]/.test(pw)) {
    issues.push('需包含大写字母')
  }
  if (policy.require_lower && !/[a-z]/.test(pw)) {
    issues.push('需包含小写字母')
  }
  if (policy.require_digit && !/\d/.test(pw)) {
    issues.push('需包含数字')
  }
  if (policy.require_special && !/[^A-Za-z0-9\s]/.test(pw)) {
    issues.push('需包含特殊字符')
  }
  if (issues.length > 0) {
    return `密码不符合安全策略：${issues.join('、')}`
  }
  return null
}

export const useBrandingStore = defineStore('branding', () => {
  const branding = ref<PlatformBranding>({ ...DEFAULT_BRANDING })
  const personalTheme = ref<BrandTheme | null>(readPersonalTheme())
  const loaded = ref<boolean>(false)

  const effectiveTheme = computed<BrandTheme>(
    () => personalTheme.value ?? branding.value.brand_theme ?? 'light',
  )

  const passwordPolicy = computed<PasswordPolicySummary>(
    () => branding.value.password_policy ?? DEFAULT_PASSWORD_POLICY,
  )

  function applyThemeAndTitle(pageTitle?: string): void {
    if (typeof document !== 'undefined') {
      const theme = effectiveTheme.value
      if (theme === 'light') {
        document.documentElement.removeAttribute('data-theme')
      } else {
        document.documentElement.setAttribute('data-theme', theme)
      }
      const brandTitle = branding.value.brand_title || '策衡'
      document.title = pageTitle ? `${pageTitle} - ${brandTitle}` : brandTitle
    }
  }

  function setBranding(next: PlatformBranding, pageTitle?: string): void {
    branding.value = {
      ...DEFAULT_BRANDING,
      ...next,
      password_policy: {
        ...DEFAULT_PASSWORD_POLICY,
        ...(next.password_policy || {}),
      },
    }
    loaded.value = true
    applyThemeAndTitle(pageTitle)
  }

  async function fetchBranding(pageTitle?: string): Promise<PlatformBranding> {
    try {
      const data = await platformApi.getBranding()
      setBranding(data, pageTitle)
    } catch {
      applyThemeAndTitle(pageTitle)
    }
    return branding.value
  }

  function setPersonalTheme(theme: BrandTheme | null, pageTitle?: string): void {
    personalTheme.value = theme
    try {
      if (theme === null) {
        localStorage.removeItem(PERSONAL_THEME_KEY)
      } else {
        localStorage.setItem(PERSONAL_THEME_KEY, theme)
      }
    } catch {
      // 忽略本地存储写入异常
    }
    applyThemeAndTitle(pageTitle)
  }

  return {
    branding,
    personalTheme,
    effectiveTheme,
    passwordPolicy,
    loaded,
    applyThemeAndTitle,
    setBranding,
    fetchBranding,
    setPersonalTheme,
  }
})
