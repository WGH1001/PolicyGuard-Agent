<script setup lang="ts">
import PlaceholderPage from '@/components/PlaceholderPage.vue'
</script>

<template>
  <PlaceholderPage
    title="关注台账"
    subtitle="企业关注的政策、申报状态与跟进记录；严格按租户隔离。"
    stage="C6 起接入"
    :bullets="[
      '关注 / 忽略 / 已申报 / 已通过等状态流转',
      '台账变更留痕，支持按企业、政策、状态筛选',
      '与申报日历联动提醒',
    ]"
  />
</template>
