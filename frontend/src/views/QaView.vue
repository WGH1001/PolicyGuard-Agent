<script setup lang="ts">
import PlaceholderPage from '@/components/PlaceholderPage.vue'
</script>

<template>
  <PlaceholderPage
    title="政策问答"
    subtitle="基于政策库与引用闸门的可溯源问答；问答记录按租户隔离。"
    stage="C5 起接入"
    :bullets="[
      '回答只引用政策库中的真实条款，不编造政策',
      '引用校验失败时进入复核队列，不做模糊兜底',
      '模型仅走公司内网网关，出口统一脱敏',
      '支持同一企业画像下的多轮追问',
    ]"
  />
</template>
