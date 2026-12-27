<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { policyDiff } from '@/api'
import type { DiffItem, PolicyDiffResponse } from '@/api/types'
import { cleanPolicyTitle } from '@/utils/policyTitle'

const props = defineProps<{
  modelValue: boolean
  policyId: string
  compareTo?: string | null
  policyTitle?: string
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
}>()

const loading = ref(false)
const errorText = ref('')
const onlyChanges = ref(false)
const diffData = ref<PolicyDiffResponse | null>(null)

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const filteredItems = computed<DiffItem[]>(() => {
  const list = diffData.value?.diff_items || []
  if (!onlyChanges.value) return list
  return list.filter((it) => it.change_type !== 'unchanged')
})

function changeLabel(t: DiffItem['change_type']): string {
  if (t === 'modified') return '已修改'
  if (t === 'added') return '新增'
  if (t === 'removed') return '删除'
  return '未变更'
}

function changeTagType(t: DiffItem['change_type']): 'warning' | 'success' | 'danger' | 'info' {
  if (t === 'modified') return 'warning'
  if (t === 'added') return 'success'
  if (t === 'removed') return 'danger'
  return 'info'
}

function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null
  const trimmed = url.trim()
  return /^https?:\/\//i.test(trimmed) ? trimmed : null
}

async function fetchDiff(): Promise<void> {
  if (!props.policyId) return
  loading.value = true
  errorText.value = ''
  diffData.value = null
  try {
    diffData.value = await policyDiff.get(props.policyId, props.compareTo || undefined)
  } catch (err) {
    const detail = (err as { response?: { data?: { detail?: { message?: string } | string } } })?.response?.data?.detail
    if (detail && typeof detail === 'object' && detail.message) {
      errorText.value = detail.message
    } else if (typeof detail === 'string') {
      errorText.value = detail
    } else {
      errorText.value = '加载新旧版本条款对照失败'
    }
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.modelValue, props.policyId, props.compareTo] as const,
  ([open]) => {
    if (open) {
      void fetchDiff()
    }
  },
)
</script>

<template>
  <el-drawer
    v-model="visible"
    :title="policyTitle ? `条款版本对照 · ${cleanPolicyTitle(policyTitle)}` : '条款级新旧版本对照'"
    size="78%"
    direction="rtl"
    destroy-on-close
  >
    <div v-loading="loading" class="diff-drawer-body">
      <el-alert
        v-if="errorText"
        type="error"
        show-icon
        :closable="false"
        :title="errorText"
      />

      <el-empty
        v-else-if="!loading && diffData && !diffData.has_diff"
        :description="diffData.message || '库内暂无该政策关联的新旧版本对照原文'"
      />

      <template v-else-if="diffData && diffData.has_diff">
        <div class="pair-meta-grid">
          <div class="meta-col old-col">
            <div class="meta-head-line">
              <el-tag size="small" type="info" effect="dark">旧版原文</el-tag>
              <el-tag v-if="diffData.old_policy?.status_marker" size="small" type="danger" effect="plain">
                {{ diffData.old_policy.status_marker }}
              </el-tag>
            </div>
            <div class="meta-title">{{ cleanPolicyTitle(diffData.old_policy?.title) }}</div>
            <div class="meta-sub">
              <span v-if="diffData.old_policy?.document_no">{{ diffData.old_policy.document_no }}</span>
              <span v-if="diffData.old_policy?.published_at">发布 {{ diffData.old_policy.published_at }}</span>
              <a
                v-if="safeExternalUrl(diffData.old_policy?.source_url)"
                :href="safeExternalUrl(diffData.old_policy?.source_url)!"
                target="_blank"
                rel="noopener noreferrer"
                class="ext-link"
              >
                原文 ↗
              </a>
            </div>
          </div>

          <div class="meta-col new-col">
            <div class="meta-head-line">
              <el-tag size="small" type="primary" effect="dark">新版原文</el-tag>
              <el-tag v-if="diffData.new_policy?.status_marker" size="small" type="danger" effect="plain">
                {{ diffData.new_policy.status_marker }}
              </el-tag>
            </div>
            <div class="meta-title">{{ cleanPolicyTitle(diffData.new_policy?.title) }}</div>
            <div class="meta-sub">
              <span v-if="diffData.new_policy?.document_no">{{ diffData.new_policy.document_no }}</span>
              <span v-if="diffData.new_policy?.published_at">发布 {{ diffData.new_policy.published_at }}</span>
              <a
                v-if="safeExternalUrl(diffData.new_policy?.source_url)"
                :href="safeExternalUrl(diffData.new_policy?.source_url)!"
                target="_blank"
                rel="noopener noreferrer"
                class="ext-link"
              >
                原文 ↗
              </a>
            </div>
          </div>
        </div>

        <div class="summary-toolbar">
          <div class="summary-pills">
            <el-tag type="warning" effect="light" size="small">修改 {{ diffData.summary.modified }}</el-tag>
            <el-tag type="success" effect="light" size="small">新增 {{ diffData.summary.added }}</el-tag>
            <el-tag type="danger" effect="light" size="small">删除 {{ diffData.summary.removed }}</el-tag>
            <el-tag type="info" effect="plain" size="small">未变更 {{ diffData.summary.unchanged }}</el-tag>
          </div>
          <el-switch v-model="onlyChanges" active-text="仅看差异项" />
        </div>

        <el-empty
          v-if="filteredItems.length === 0"
          description="当前筛选条件下无差异条款"
        />

        <div v-else class="diff-list">
          <div
            v-for="item in filteredItems"
            :key="item.index"
            class="diff-row"
            :class="`type-${item.change_type}`"
          >
            <div class="row-head">
              <el-tag :type="changeTagType(item.change_type)" size="small" effect="plain">
                {{ changeLabel(item.change_type) }}
              </el-tag>
              <span class="row-loc">
                旧：{{ item.old_clause?.clause_no || '（无对应条款）' }}
                <template v-if="item.old_clause?.status_marker"> {{ item.old_clause.status_marker }}</template>
              </span>
              <span class="row-sep">→</span>
              <span class="row-loc">
                新：{{ item.new_clause?.clause_no || '（已删减）' }}
                <template v-if="item.new_clause?.status_marker"> {{ item.new_clause.status_marker }}</template>
              </span>
            </div>

            <div class="row-cols">
              <div class="side-pane">
                <template v-if="!item.old_clause">
                  <span class="empty-side">（新版新增条款）</span>
                </template>
                <template v-else-if="item.change_type === 'modified' && item.inline_spans.length">
                  <template v-for="(sp, si) in item.inline_spans" :key="`o-${si}`">
                    <del v-if="sp.op === 'delete' || sp.op === 'replace'" class="diff-del">{{ sp.old }}</del>
                    <span v-else-if="sp.op === 'equal'">{{ sp.old }}</span>
                  </template>
                </template>
                <template v-else-if="item.change_type === 'removed'">
                  <del class="diff-del">{{ item.old_clause.text }}</del>
                </template>
                <template v-else>
                  {{ item.old_clause.text }}
                </template>
              </div>

              <div class="side-pane">
                <template v-if="!item.new_clause">
                  <span class="empty-side">（新版已删除）</span>
                </template>
                <template v-else-if="item.change_type === 'modified' && item.inline_spans.length">
                  <template v-for="(sp, si) in item.inline_spans" :key="`n-${si}`">
                    <ins v-if="sp.op === 'insert' || sp.op === 'replace'" class="diff-ins">{{ sp.new }}</ins>
                    <span v-else-if="sp.op === 'equal'">{{ sp.new }}</span>
                  </template>
                </template>
                <template v-else-if="item.change_type === 'added'">
                  <ins class="diff-ins">{{ item.new_clause.text }}</ins>
                </template>
                <template v-else>
                  {{ item.new_clause.text }}
                </template>
              </div>
            </div>
          </div>
        </div>

        <el-alert
          type="info"
          :closable="false"
          show-icon
          class="disclaimer-bar"
          :title="diffData.disclaimer"
        />
      </template>
    </div>
  </el-drawer>
</template>

<style scoped>
.diff-drawer-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-height: 220px;
}

.pair-meta-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.meta-col {
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 12px 14px;
  background: var(--el-fill-color-lighter);
}

.meta-col.new-col {
  background: var(--blue-soft);
  border-color: var(--blue);
}

.meta-head-line {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}

.meta-title {
  font-size: 14px;
  font-weight: 700;
  color: var(--navy);
  line-height: 1.45;
}

.meta-sub {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 12px;
  color: var(--mut);
}

.ext-link {
  color: var(--blue);
  text-decoration: none;
}

.ext-link:hover {
  text-decoration: underline;
}

.summary-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.summary-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.diff-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.diff-row {
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 10px 12px;
  background: var(--card);
}

.diff-row.type-modified {
  border-left: 3px solid var(--amber);
}

.diff-row.type-added {
  border-left: 3px solid var(--green);
}

.diff-row.type-removed {
  border-left: 3px solid var(--red);
}

.row-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--mut);
}

.row-sep {
  color: var(--mut);
}

.row-cols {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.side-pane {
  font-size: 13px;
  line-height: 1.7;
  color: var(--txt);
  background: var(--el-fill-color-lighter);
  border-radius: 8px;
  padding: 8px 10px;
  white-space: pre-wrap;
  word-break: break-word;
}

.empty-side {
  color: var(--mut);
  font-style: italic;
}

.diff-del {
  background: var(--red-soft);
  color: var(--red);
  text-decoration: line-through;
  padding: 0 2px;
  border-radius: 2px;
}

.diff-ins {
  background: var(--green-soft);
  color: var(--green);
  text-decoration: none;
  padding: 0 2px;
  border-radius: 2px;
}

.disclaimer-bar {
  margin-top: 4px;
  border-radius: 10px;
}

@media (max-width: 900px) {
  .pair-meta-grid,
  .row-cols {
    grid-template-columns: 1fr;
  }
}
</style>
