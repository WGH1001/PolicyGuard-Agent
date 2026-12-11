<script setup lang="ts">
import PlaceholderPage from '@/components/PlaceholderPage.vue'
</script>

<template>
  <PlaceholderPage
    title="政策复核"
    subtitle="全局政策库、条款与来源台账的复核队列；仅审核用户与系统管理员可用。"
    stage="C8 起接入"
    :bullets="[
      '引用闸门失败项进入复核队列',
      '旧版本条款显示 [状态:<status>] 标记',
      '复核动作写审计日志，不覆盖原始来源',
      '36 篇仅外链政策统一标注「正文待补充（仅外链）」',
    ]"
  />
</template>
