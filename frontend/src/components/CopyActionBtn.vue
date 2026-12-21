<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index'
import { copyText } from '@/utils/clipboard'

const props = withDefaults(
  defineProps<{
    text: string
    label?: string
    copiedLabel?: string
    size?: 'small' | 'default'
    link?: boolean
  }>(),
  {
    label: '复制',
    copiedLabel: '已复制',
    size: 'small',
    link: true,
  },
)

const copied = ref(false)
let resetTimer: ReturnType<typeof setTimeout> | null = null

async function handleCopy(): Promise<void> {
  const value = (props.text || '').trim()
  if (!value) {
    ElMessage.warning('暂无可复制内容')
    return
  }
  const ok = await copyText(value)
  if (!ok) {
    ElMessage.warning('当前浏览器环境暂不支持自动复制，请手动选中复制')
    return
  }
  copied.value = true
  ElMessage.success('已复制到剪贴板')
  if (resetTimer) {
    clearTimeout(resetTimer)
  }
  resetTimer = setTimeout(() => {
    copied.value = false
    resetTimer = null
  }, 1800)
}

onBeforeUnmount(() => {
  if (resetTimer) {
    clearTimeout(resetTimer)
    resetTimer = null
  }
})
</script>

<template>
  <el-button
    :link="link"
    :plain="!link"
    :size="size"
    :type="copied ? 'success' : 'info'"
    :disabled="!text || !text.trim()"
    class="copy-action-btn"
    @click.stop="handleCopy"
  >
    {{ copied ? copiedLabel : label }}
  </el-button>
</template>

<style scoped>
.copy-action-btn {
  font-weight: 500;
}
</style>
