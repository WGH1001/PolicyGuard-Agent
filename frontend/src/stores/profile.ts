import { ref } from 'vue'
import { defineStore } from 'pinia'
import { profileApi } from '@/api'
import type { EnterpriseItem } from '@/api/types'

export const useProfileStore = defineStore('profile', () => {
  const activeProfile = ref<EnterpriseItem | null>(null)
  const loading = ref(false)
  const loaded = ref(false)

  async function fetchActive(): Promise<EnterpriseItem | null> {
    loading.value = true
    try {
      const data = await profileApi.getActive()
      activeProfile.value = data
      loaded.value = true
      return data
    } catch (err: unknown) {
      const status = (err as { response?: { status?: number } })?.response?.status
      if (status === 404) {
        activeProfile.value = null
      }
      loaded.value = true
      return null
    } finally {
      loading.value = false
    }
  }

  function setActive(item: EnterpriseItem | null): void {
    activeProfile.value = item
    loaded.value = true
  }

  function clear(): void {
    activeProfile.value = null
    loaded.value = false
  }

  return {
    activeProfile,
    loading,
    loaded,
    fetchActive,
    setActive,
    clear,
  }
})
