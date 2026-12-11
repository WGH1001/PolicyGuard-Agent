<script setup lang="ts">
import PlaceholderPage from '@/components/PlaceholderPage.vue'
</script>

<template>
  <PlaceholderPage
    title="申报日历"
    subtitle="按政策申报窗口生成时间轴与提醒；按租户隔离。"
    stage="C6 起接入"
    :bullets="[
      '常年受理 / 分批受理 / 截止日期三类窗口',
      '临近截止、材料缺口、状态变更提醒',
      '与关注台账、材料清点联动',
    ]"
  />
</template>
