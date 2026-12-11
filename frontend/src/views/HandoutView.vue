<script setup lang="ts">
import PlaceholderPage from '@/components/PlaceholderPage.vue'
</script>

<template>
  <PlaceholderPage
    title="材料清点"
    subtitle="按匹配政策逐项核对申报材料，生成可打印的清点单。"
    stage="C5 起接入"
    :bullets="[
      '按适用条件拆解材料清单',
      '已备 / 缺失 / 不适用三态标记',
      '引用条款坐标，便于复核',
      '不输出资质结论，只做材料清点与风险提示',
    ]"
  />
</template>
