<script setup lang="ts">
import PlaceholderPage from '@/components/PlaceholderPage.vue'
</script>

<template>
  <PlaceholderPage
    title="企业画像"
    subtitle="按租户隔离的企业基础信息、地区、行业、资质与人员规模。"
    stage="C2 起接入"
    :bullets="[
      '企业档案：统一社会信用代码、注册地、行业、人员规模',
      '资质清单：高企、专精特新、ISO、行业许可证',
      '数据隔离：企业画像严格按租户隔离，不跨租户可见',
    ]"
  />
</template>
