<script setup lang="ts">
import PlaceholderPage from '@/components/PlaceholderPage.vue'
</script>

<template>
  <PlaceholderPage
    title="匹配结果"
    subtitle="确定性权重打分：地区、行业、类型、关键词、时效性；结果按租户隔离。"
    stage="C2 起接入"
    :bullets="[
      '强匹配 ≥ 0.70 / 可申报 ≥ 0.40 / 低匹配，低匹配封顶',
      'Decimal 权重计算，禁止浮点误差影响排序',
      '每条匹配结果保留命中的条件与条款坐标',
      '177 条黄金条件作为回归基准',
    ]"
  />
</template>
