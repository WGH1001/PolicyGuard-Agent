<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { searchApi } from '@/api'
import type { SearchCategory, SearchItem, SearchSortBy } from '@/api/types'
import { cleanPolicyTitle } from '@/utils/policyTitle'

const route = useRoute()
const router = useRouter()

const queryInput = ref<string>('')
const activeQuery = ref<string>('')
const category = ref<SearchCategory>('all')
const sortBy = ref<SearchSortBy>('relevance')
const policyStatus = ref<string>('')
const currentPage = ref<number>(1)
const pageSize = 20

const loading = ref(false)
const total = ref(0)
const items = ref<SearchItem[]>([])
const emptyHint = ref<string | null>('请输入关键词以检索政策库、关注台账、问答记录与主体画像')
const counts = ref<Record<SearchCategory, number>>({
  all: 0,
  policy: 0,
  watchlist: 0,
  qa: 0,
  enterprise: 0,
})

const CATEGORY_TABS: Array<{ key: SearchCategory; label: string }> = [
  { key: 'all', label: '全部' },
  { key: 'policy', label: '政策库' },
  { key: 'watchlist', label: '关注台账' },
  { key: 'qa', label: '政策问答' },
  { key: 'enterprise', label: '主体画像' },
]

function displayItemTitle(item: SearchItem): string {
  if (item.category === 'policy' || item.category === 'watchlist') {
    return cleanPolicyTitle(item.title)
  }
  return item.title
}

function highlightParts(text: string, kw: string): Array<{ text: string; hit: boolean }> {
  const src = text || ''
  const needle = (kw || '').trim()
  if (!src || !needle) return [{ text: src, hit: false }]
  const lowerSrc = src.toLowerCase()
  const lowerNeedle = needle.toLowerCase()
  const out: Array<{ text: string; hit: boolean }> = []
  let idx = 0
  while (idx < src.length) {
    const pos = lowerSrc.indexOf(lowerNeedle, idx)
    if (pos === -1) {
      out.push({ text: src.slice(idx), hit: false })
      break
    }
    if (pos > idx) {
      out.push({ text: src.slice(idx, pos), hit: false })
    }
    out.push({ text: src.slice(pos, pos + needle.length), hit: true })
    idx = pos + needle.length
  }
  return out
}

function catTagType(cat: SearchCategory): 'primary' | 'success' | 'warning' | 'info' {
  if (cat === 'policy') return 'primary'
  if (cat === 'watchlist') return 'warning'
  if (cat === 'qa') return 'success'
  return 'info'
}

async function runSearch(): Promise<void> {
  const q = queryInput.value.trim()
  activeQuery.value = q
  if (!q) {
    items.value = []
    total.value = 0
    counts.value = { all: 0, policy: 0, watchlist: 0, qa: 0, enterprise: 0 }
    emptyHint.value = '请输入关键词以检索政策库、关注台账、问答记录与主体画像'
    return
  }
  loading.value = true
  try {
    const res = await searchApi.search({
      q,
      category: category.value,
      policy_status: policyStatus.value || undefined,
      sort_by: sortBy.value,
      page: currentPage.value,
      page_size: pageSize,
    })
    items.value = res.items || []
    total.value = res.total || 0
    emptyHint.value = res.empty_hint
    counts.value = {
      all: res.counts?.all || 0,
      policy: res.counts?.policy || 0,
      watchlist: res.counts?.watchlist || 0,
      qa: res.counts?.qa || 0,
      enterprise: res.counts?.enterprise || 0,
    }
  } catch (err: unknown) {
    const axiosErr = err as { response?: { data?: { detail?: unknown } }; message?: string }
    const detail = axiosErr?.response?.data?.detail
    const msg =
      typeof detail === 'string'
        ? detail
        : detail && typeof detail === 'object' && 'message' in detail
          ? String((detail as { message?: unknown }).message)
          : axiosErr?.message || '全站检索失败'
    ElMessage.error(msg)
  } finally {
    loading.value = false
  }
}

function handleSubmit(): void {
  currentPage.value = 1
  const q = queryInput.value.trim()
  void router.replace({ path: '/search', query: q ? { q } : {} })
  void runSearch()
}

function handleNavigate(item: SearchItem): void {
  if (item.link_path && item.link_path.startsWith('/')) {
    void router.push(item.link_path)
  }
}

watch(
  () => route.query.q,
  (nextQ) => {
    const val = typeof nextQ === 'string' ? nextQ : ''
    if (val !== queryInput.value) {
      queryInput.value = val
      currentPage.value = 1
      void runSearch()
    }
  },
)

watch([category, sortBy, policyStatus], () => {
  currentPage.value = 1
  if (activeQuery.value) {
    void runSearch()
  }
})

onMounted(() => {
  const initialQ = typeof route.query.q === 'string' ? route.query.q : ''
  queryInput.value = initialQ
  if (initialQ.trim()) {
    void runSearch()
  }
})
</script>

<template>
  <div class="page-container search-page">
    <div class="page-hd">
      <div>
        <h1>全站联合检索</h1>
        <div class="sub">
          跨全局政策库与当前租户关注的台账、问答记录、主体画像统一检索 · 严格隔离跨租户数据
        </div>
      </div>
    </div>

    <div class="cra-card search-bar-card">
      <div class="search-row">
        <el-input
          v-model="queryInput"
          size="large"
          placeholder="输入关键词（如 高新技术、专精特新、双湃、陶耀东、工业软件）"
          clearable
          class="search-input"
          @keyup.enter="handleSubmit"
          @clear="handleSubmit"
        />
        <el-button type="primary" size="large" :loading="loading" @click="handleSubmit">
          搜索
        </el-button>
      </div>

      <div class="filter-row">
        <el-radio-group v-model="category" size="small">
          <el-radio-button v-for="tab in CATEGORY_TABS" :key="tab.key" :value="tab.key">
            {{ tab.label }}（{{ counts[tab.key] }}）
          </el-radio-button>
        </el-radio-group>

        <div class="filter-right">
          <el-select v-model="policyStatus" clearable placeholder="政策状态" size="small" style="width: 120px">
            <el-option label="现行" value="active" />
            <el-option label="修订" value="revised" />
            <el-option label="废止" value="repealed" />
            <el-option label="被替代" value="superseded" />
            <el-option label="已截止" value="closed" />
          </el-select>

          <el-select v-model="sortBy" size="small" style="width: 130px">
            <el-option label="按相关性" value="relevance" />
            <el-option label="最新优先" value="time_desc" />
            <el-option label="最早优先" value="time_asc" />
          </el-select>
        </div>
      </div>
    </div>

    <div v-loading="loading" class="results-wrap">
      <div v-if="items.length === 0" class="cra-card">
        <el-empty :description="emptyHint || '暂无匹配结果'" :image-size="80" />
      </div>

      <div
        v-for="(item, idx) in items"
        :key="`${item.category}-${idx}-${item.link_path}`"
        class="cra-card result-card"
        @click="handleNavigate(item)"
      >
        <div class="result-head">
          <div class="result-badges">
            <el-tag :type="catTagType(item.category)" size="small" effect="plain">
              {{ item.category_label }}
            </el-tag>
            <el-tag v-if="item.status_label" size="small" effect="light">
              {{ item.status_label }}
            </el-tag>
            <el-tag v-if="item.body_status_label" type="warning" size="small" effect="plain">
              {{ item.body_status_label }}
            </el-tag>
            <el-tag v-for="t in item.tags" :key="t" size="small" type="info" effect="plain">
              {{ t }}
            </el-tag>
          </div>
          <span v-if="item.date_label" class="result-date">{{ item.date_label }}</span>
        </div>

        <h3 class="result-title">
          <template v-for="(part, pidx) in highlightParts(displayItemTitle(item), activeQuery)" :key="pidx">
            <mark v-if="part.hit" class="kw-mark">{{ part.text }}</mark>
            <span v-else>{{ part.text }}</span>
          </template>
        </h3>

        <p v-if="item.snippet" class="result-snippet">
          <template v-for="(part, pidx) in highlightParts(item.snippet, activeQuery)" :key="pidx">
            <mark v-if="part.hit" class="kw-mark">{{ part.text }}</mark>
            <span v-else>{{ part.text }}</span>
          </template>
        </p>

        <div class="result-foot">
          <span class="hit-field">命中维度：{{ item.matched_field || '内容' }}</span>
          <span class="jump-link">点击查看详情 →</span>
        </div>
      </div>

      <div v-if="total > pageSize" class="pager-bar">
        <el-pagination
          v-model:current-page="currentPage"
          :page-size="pageSize"
          :total="total"
          layout="total, prev, pager, next"
          @current-change="runSearch"
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
.search-bar-card {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.search-row {
  display: flex;
  gap: 10px;
}

.search-input {
  flex: 1;
}

.filter-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.filter-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.results-wrap {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.result-card {
  margin-bottom: 0;
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s;
}

.result-card:hover {
  border-color: var(--blue);
  box-shadow: var(--shadow-md);
}

.result-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.result-badges {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.result-date {
  font-size: 12px;
  color: var(--mut);
}

.result-title {
  margin: 10px 0 6px;
  font-size: 15.5px;
  font-weight: 700;
  color: var(--navy);
}

.result-snippet {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--txt-sec);
}

.kw-mark {
  background: #fef08a;
  color: #0f172a;
  padding: 0 2px;
  border-radius: 3px;
}

.result-foot {
  margin-top: 10px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
}

.hit-field {
  color: var(--mut);
}

.jump-link {
  color: var(--blue);
  font-weight: 600;
}

.pager-bar {
  display: flex;
  justify-content: flex-end;
  padding-top: 4px;
}
</style>
