import { ref } from 'vue'
import { defineStore } from 'pinia'
import { get } from '@/api/http'

/** GET /api/config/ui 运行期 UI 开关（默认关闭演示账号；仅双锁开启时返回）。 */
export interface DemoAccountOption {
  username: string
  display_name: string
  role: 'admin' | 'reviewer' | 'reader' | string
  role_label: string
  password: string
}

export interface UiFlagsConfig {
  show_demo_login: boolean
  show_roadmap: boolean
  demo_accounts: DemoAccountOption[]
}

export const useAppStore = defineStore('app', () => {
  const envBadge = ref<string>('内网预审版')
  const appVersion = ref<string>('1.0.0')
  const sidebarCollapsed = ref<boolean>(false)

  const uiFlags = ref<UiFlagsConfig>({
    show_demo_login: false,
    show_roadmap: false,
    demo_accounts: [],
  })
  const uiFlagsLoaded = ref<boolean>(false)
  let uiConfigPromise: Promise<UiFlagsConfig> | null = null

  async function fetchUiConfig(): Promise<UiFlagsConfig> {
    if (uiFlagsLoaded.value) {
      return uiFlags.value
    }
    if (uiConfigPromise) {
      return uiConfigPromise
    }
    uiConfigPromise = get<UiFlagsConfig>('/config/ui')
      .then((res) => {
        uiFlags.value = {
          show_demo_login: res?.show_demo_login === true,
          show_roadmap: res?.show_roadmap === true,
          demo_accounts: Array.isArray(res?.demo_accounts) ? res.demo_accounts : [],
        }
        envBadge.value = '内网预审版'
        uiFlagsLoaded.value = true
        return uiFlags.value
      })
      .catch(() => {
        uiFlags.value = {
          show_demo_login: false,
          show_roadmap: false,
          demo_accounts: [],
        }
        uiFlagsLoaded.value = true
        return uiFlags.value
      })
      .finally(() => {
        uiConfigPromise = null
      })
    return uiConfigPromise
  }

  let versionLoaded = false
  async function fetchVersion(): Promise<string> {
    if (versionLoaded) return appVersion.value
    try {
      const res = await get<{ version?: string }>('/health')
      if (res && typeof res.version === 'string' && res.version.trim()) {
        appVersion.value = res.version.trim()
      }
    } catch {
      // 保持默认前端版本号
    } finally {
      versionLoaded = true
    }
    return appVersion.value
  }

  function toggleSidebar(): void {
    sidebarCollapsed.value = !sidebarCollapsed.value
  }

  void fetchUiConfig()
  void fetchVersion()

  return {
    envBadge,
    appVersion,
    sidebarCollapsed,
    uiFlags,
    uiFlagsLoaded,
    fetchUiConfig,
    fetchVersion,
    toggleSidebar,
  }
})
