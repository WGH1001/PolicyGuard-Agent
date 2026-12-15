<script setup lang="ts">
import type { CitationItem } from '@/api/types'

defineProps<{
  citations: CitationItem[]
  title?: string
}>()

const emit = defineEmits<{
  (e: 'locate', item: CitationItem): void
}>()

function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null
  const trimmed = url.trim()
  if (/^https?:\/\//i.test(trimmed)) return trimmed
  return null
}

function clauseLabel(item: CitationItem): string {
  if (item.clause_no && item.clause_no.trim()) return item.clause_no.trim()
  if (item.clause_seq) return `原文段 ${item.clause_seq}`
  return '原文摘录'
}

function policyStatusLabel(status: string): string {
  if (status === 'closed') return '已关闭/失效'
  if (status === 'expired') return '已过期'
  if (status === 'superseded') return '已被替代'
  if (status === 'revoked' || status === 'repealed') return '已废止'
  return status
}
</script>

<template>
  <div class="citation-panel">
    <div v-if="title" class="panel-title">{{ title }}</div>
    <div v-if="!citations.length" class="empty-hint">暂无关联引用</div>
    <div v-else class="citation-list">
      <div
        v-for="(item, idx) in citations"
        :key="`${item.section}-${item.citation_index}-${idx}`"
        class="citation-card"
        :class="{ 'is-non-active': item.policy_status && item.policy_status !== 'active' }"
        @click="emit('locate', item)"
      >
        <div class="citation-head">
          <div class="head-left">
            <el-tag size="small" effect="plain">{{ clauseLabel(item) }}</el-tag>
            <span v-if="item.page_no" class="meta-chip">第 {{ item.page_no }} 页</span>
            <el-tag
              v-if="item.policy_status && item.policy_status !== 'active'"
              type="danger"
              size="small"
              effect="dark"
            >
              [状态:{{ item.policy_status }}] · {{ policyStatusLabel(item.policy_status) }}
            </el-tag>
          </div>
          <span class="locate-hint">定位原文 →</span>
        </div>

        <blockquote class="citation-quote">“{{ item.quote }}”</blockquote>

        <div class="citation-foot">
          <span class="section-chip">所属段落：{{ item.section }}</span>
          <a
            v-if="safeExternalUrl(item.source_url)"
            :href="safeExternalUrl(item.source_url)!"
            target="_blank"
            rel="noopener noreferrer"
            class="source-link"
            @click.stop
          >
            查看官方原文 ↗
          </a>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.citation-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.panel-title {
  font-size: 13px;
  font-weight: 700;
  color: var(--navy);
}

.empty-hint {
  font-size: 12.5px;
  color: var(--mut);
}

.citation-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.citation-card {
  border: 1px solid var(--line);
  border-radius: 10px;
  background: #f8fafc;
  padding: 10px 12px;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.citation-card:hover {
  border-color: var(--blue);
  background: #f0f7ff;
}

.citation-card.is-non-active {
  border-color: #f5c2c7;
  background: #fff5f5;
}

.citation-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.head-left {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.meta-chip {
  font-size: 11.5px;
  color: var(--mut);
}

.locate-hint {
  font-size: 12px;
  color: var(--blue);
  font-weight: 500;
}

.citation-quote {
  margin: 8px 0 6px;
  padding: 6px 10px;
  border-left: 3px solid var(--blue);
  background: #ffffff;
  font-size: 13px;
  line-height: 1.6;
  color: var(--txt);
  border-radius: 0 6px 6px 0;
}

.citation-card.is-non-active .citation-quote {
  border-left-color: #dc2626;
}

.citation-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--mut);
}

.source-link {
  color: var(--blue);
  text-decoration: none;
}

.source-link:hover {
  text-decoration: underline;
}
</style>
