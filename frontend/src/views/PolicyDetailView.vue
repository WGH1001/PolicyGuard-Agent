<script setup lang="ts">
import { useRoute } from 'vue-router'
import PlaceholderPage from '@/components/PlaceholderPage.vue'

const route = useRoute()
</script>

<template>
  <PlaceholderPage
    title="政策详情"
    :subtitle="`政策 ID：${route.params.id} · 正文、条款坐标与五段解读在 C4 起接入。`"
    stage="C4 起接入"
    :bullets="[
      '正文阅读：按条款坐标高亮引用片段',
      '五段解读：政策原文、适用条件、材料清单、办理流程、风险提示',
      '引用闸门：固定五段、逐字切片、来源 SHA 与事实 token 校验',
      '36 篇仅外链政策不进入自动解读与引用闸门',
    ]"
  />
</template>
