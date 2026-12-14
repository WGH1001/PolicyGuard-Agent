<script setup lang="ts">
import { computed } from 'vue'
import type { AttributeState, EnterpriseItem } from '@/api/types'

const props = defineProps<{
  item: EnterpriseItem
  compact?: boolean
}>()

const emit = defineEmits<{
  (e: 'edit', item: EnterpriseItem): void
  (e: 'activate', item: EnterpriseItem): void
  (e: 'archive', item: EnterpriseItem): void
}>()

const ATTR_LABELS: Array<{ key: string; label: string }> = [
  { key: 'region_code', label: '所在地区' },
  { key: 'industry_code', label: '所属行业' },
  { key: 'scale', label: '企业规模' },
  { key: 'policy_types', label: '关注类型' },
  { key: 'qualifications', label: '已有资质' },
  { key: 'keywords', label: '核心关键词' },
]

function stateText(state?: AttributeState | string): string {
  if (state === 'KNOWN') return '已知'
  if (state === 'NOT_APPLICABLE') return '不适用'
  return '待补充'
}

function stateTagType(state?: AttributeState | string): 'success' | 'info' | 'warning' {
  if (state === 'KNOWN') return 'success'
  if (state === 'NOT_APPLICABLE') return 'info'
  return 'warning'
}

const isConfirmed = computed(() => props.item.profile_status === 'confirmed')
const isArchived = computed(() => Boolean(props.item.archived_at))
const confirmedAtLabel = computed(() => {
  if (!props.item.confirmed_at) return '尚未确认'
  return props.item.confirmed_at.replace('T', ' ').slice(0, 16)
})
</script>

<template>
  <el-card shadow="never" class="profile-card" :class="{ 'is-active': item.is_active, 'is-archived': isArchived }">
    <div class="card-top">
      <div class="title-wrap">
        <div class="ent-name">{{ item.name }}</div>
        <div class="badge-row">
          <el-tag v-if="item.is_active && !isArchived" type="primary" effect="dark" size="small">当前激活</el-tag>
          <el-tag v-if="isArchived" type="info" effect="plain" size="small">已归档</el-tag>
          <el-tag v-else :type="isConfirmed ? 'success' : 'warning'" effect="plain" size="small">
            {{ isConfirmed ? '画像已确认' : '待人工确认' }}
          </el-tag>
          <span class="meta-time">确认时间：{{ confirmedAtLabel }}</span>
        </div>
      </div>

      <div v-if="!compact && !isArchived" class="card-actions">
        <el-button size="small" @click="emit('edit', item)">编辑 / 确认</el-button>
        <el-button v-if="!item.is_active" type="primary" size="small" plain @click="emit('activate', item)">
          设为激活
        </el-button>
        <el-button size="small" type="danger" plain @click="emit('archive', item)">归档</el-button>
      </div>
    </div>

    <div class="fact-grid">
      <div class="fact-cell">
        <span class="fact-label">所在地区</span>
        <span class="fact-value">{{ item.region_name || '待补充' }}</span>
      </div>
      <div class="fact-cell">
        <span class="fact-label">所属行业</span>
        <span class="fact-value">{{ item.industry_name || '待补充' }}</span>
      </div>
      <div class="fact-cell">
        <span class="fact-label">企业规模</span>
        <span class="fact-value">{{ item.scale || '待补充' }}</span>
      </div>
      <div class="fact-cell">
        <span class="fact-label">关注政策类型</span>
        <div v-if="item.policy_types.length" class="tag-list">
          <el-tag v-for="pt in item.policy_types" :key="pt" size="small" type="info" effect="plain">{{ pt }}</el-tag>
        </div>
        <span v-else class="fact-muted">待补充</span>
      </div>
      <div class="fact-cell wide">
        <span class="fact-label">已有资质</span>
        <div v-if="item.qualifications.length" class="tag-list">
          <el-tag v-for="qual in item.qualifications" :key="qual" size="small" type="success" effect="light">{{ qual }}</el-tag>
        </div>
        <span v-else class="fact-muted">待补充</span>
      </div>
      <div class="fact-cell wide">
        <span class="fact-label">核心关键词</span>
        <div v-if="item.keywords.length" class="tag-list">
          <el-tag v-for="kw in item.keywords" :key="kw" size="small" effect="plain">{{ kw }}</el-tag>
        </div>
        <span v-else class="fact-muted">待补充</span>
      </div>
    </div>

    <div class="attr-strip">
      <span class="strip-title">属性完整性：</span>
      <span v-for="attr in ATTR_LABELS" :key="attr.key" class="attr-pill">
        <span>{{ attr.label }}</span>
        <el-tag :type="stateTagType(item.attribute_status[attr.key])" size="small" effect="plain">
          {{ stateText(item.attribute_status[attr.key]) }}
        </el-tag>
      </span>
    </div>

    <div class="card-note">
      仅保存轻量画像信息用于后续政策预检，不采集财务报表、人员明细、社保记录及申报材料原件，不构成资格认定。
    </div>
  </el-card>
</template>

<style scoped>
.profile-card {
  border-radius: 12px;
  border: 1px solid var(--line);
  background: var(--card);
}

.profile-card.is-active {
  border-color: #93c5fd;
  box-shadow: 0 4px 16px rgba(37, 99, 235, 0.08);
}

.profile-card.is-archived {
  background: #f8fafc;
  opacity: 0.85;
}

.card-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
}

.ent-name {
  font-size: 16px;
  font-weight: 800;
  color: var(--navy);
}

.badge-row {
  margin-top: 6px;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.meta-time {
  font-size: 12px;
  color: var(--mut);
}

.card-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.fact-grid {
  margin-top: 14px;
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

.fact-cell {
  background: #f8fafc;
  border: 1px solid #eef2f6;
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.fact-cell.wide {
  grid-column: span 2;
}

.fact-label {
  font-size: 11.5px;
  color: var(--mut);
}

.fact-value {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--navy);
}

.fact-muted {
  font-size: 12.5px;
  color: #94a3b8;
}

.tag-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.attr-strip {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.strip-title {
  font-size: 12px;
  color: var(--mut);
  font-weight: 600;
}

.attr-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: var(--txt-sec);
}

.card-note {
  margin-top: 10px;
  font-size: 11.5px;
  color: #94a3b8;
}

@media (max-width: 1100px) {
  .fact-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
