<script setup lang="ts">
defineProps<{
  title: string
  subtitle?: string
  stage?: string
  bullets?: string[]
}>()
</script>

<template>
  <div class="placeholder-page">
    <div class="page-head">
      <div>
        <h2>{{ title }}</h2>
        <p v-if="subtitle">{{ subtitle }}</p>
      </div>
      <el-tag type="info" effect="plain">{{ stage || 'C1 起接入' }}</el-tag>
    </div>

    <el-card shadow="never" class="placeholder-card">
      <div class="placeholder-body">
        <div class="placeholder-mark">策衡</div>
        <div class="placeholder-title">基座已就绪，业务模块待接入</div>
        <div class="placeholder-desc">
          C0 只交付登录、用户/部门、审计、改密、模型配置与内网模型锁。
          本页面的政策数据、画像、匹配、解读与台账能力将在后续任务卡中接入。
        </div>
        <ul v-if="bullets && bullets.length" class="placeholder-list">
          <li v-for="item in bullets" :key="item">{{ item }}</li>
        </ul>
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.placeholder-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.page-head h2 {
  margin: 0;
  font-size: 20px;
  color: var(--navy);
}

.page-head p {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--mut);
  line-height: 1.6;
}

.placeholder-card {
  border-radius: 12px;
}

.placeholder-body {
  padding: 28px 8px;
  text-align: center;
}

.placeholder-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 56px;
  height: 56px;
  margin-bottom: 14px;
  border-radius: 16px;
  background: linear-gradient(135deg, var(--blue), var(--indigo));
  color: #fff;
  font-weight: 800;
  font-size: 16px;
}

.placeholder-title {
  font-size: 16px;
  font-weight: 700;
  color: var(--navy);
}

.placeholder-desc {
  max-width: 620px;
  margin: 10px auto 0;
  font-size: 13px;
  color: var(--mut);
  line-height: 1.8;
}

.placeholder-list {
  display: inline-block;
  margin: 18px auto 0;
  padding-left: 20px;
  text-align: left;
  color: #475569;
  font-size: 13px;
  line-height: 2;
}
</style>
