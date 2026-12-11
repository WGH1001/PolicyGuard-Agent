<script setup lang="ts">
import PlaceholderPage from '@/components/PlaceholderPage.vue'
</script>

<template>
  <PlaceholderPage
    title="政策库"
    subtitle="全局共享的政策、条款与来源台账；仅系统管理员可维护与复核。"
    stage="C1 起接入"
    :bullets="[
      '167 篇政策：131 篇有正文，36 篇标注「正文待补充（仅外链）」',
      '19,375 条条款坐标：每条引用可回溯到原文 char_start / char_end',
      '来源台账：14 条来源 + 1 条语料来源，SHA 校验全量通过',
      '后续采集：优先补充 20–30 条真实北京/国家 2027 或常年受理政策',
    ]"
  />
</template>
