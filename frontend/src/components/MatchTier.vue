<script lang="ts">
import { ref } from 'vue'
import { watchlistApi } from '@/api'

interface ClaimedBadge {
  status: string
  status_label: string
  is_expired: boolean
}

const sharedClaimed = ref<Record<string, ClaimedBadge>>({})
let sharedMounted = 0
let sharedLoaded = false
let sharedInflight: Promise<void> | null = null
let sharedAuthKey = ''

function currentAuthKey(): string {
  try {
    return localStorage.getItem('policyguard_auth') || ''
  } catch {
    return ''
  }
}

async function ensureWatchlistLoaded(): Promise<void> {
  const key = currentAuthKey()
  if (key !== sharedAuthKey) {
    sharedAuthKey = key
    sharedLoaded = false
    sharedClaimed.value = {}
  }
  if (sharedLoaded) return
  if (sharedInflight) {
    await sharedInflight
    return
  }
  sharedInflight = (async () => {
    try {
      const res = await watchlistApi.list()
      const next: Record<string, ClaimedBadge> = {}
      for (const it of res.items || []) {
        next[it.policy_id] = {
          status: it.status,
          status_label: it.status_label,
          is_expired: it.is_expired,
        }
      }
      sharedClaimed.value = next
      sharedLoaded = true
    } catch {
      // 无激活企业 / 画像未确认等由雷达页统一引导，不在此处刷报错
      sharedLoaded = true
    } finally {
      sharedInflight = null
    }
  })()
  await sharedInflight
}
</script>

<script setup lang="ts">
import { onMounted, onUnmounted, ref as localRef } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index'
import type { MatchItem, MatchRelevance } from '@/api/types'
import { cleanPolicyTitle } from '@/utils/policyTitle'

defineProps<{
  tier: MatchRelevance
  title: string
  thresholdLabel: string
  items: MatchItem[]
  asOf: string
}>()

const expandedKeys = localRef<Record<string, boolean>>({})
const claimingId = localRef<string | null>(null)

function claimedInfo(policyId: string): ClaimedBadge | null {
  return sharedClaimed.value[policyId] || null
}

async function handleClaim(item: MatchItem): Promise<void> {
  if (claimingId.value) return
  claimingId.value = item.policy_id
  try {
    const created = await watchlistApi.claim({ policy_id: item.policy_id })
    sharedClaimed.value = {
      ...sharedClaimed.value,
      [item.policy_id]: {
        status: created.status,
        status_label: created.status_label,
        is_expired: created.is_expired,
      },
    }
    if (created.is_expired) {
      ElMessage.warning('该政策当前非现行状态，已以「已失效」记录加入关注台账并标红提示')
    } else {
      ElMessage.success('已加入关注台账，并同步生成对应申报日历节点')
    }
  } catch (err) {
    const detail = (err as { response?: { data?: { detail?: { code?: string; message?: string } | string } } })?.response?.data?.detail
    if (detail && typeof detail === 'object') {
      if (detail.code === 'watchlist_already_exists') {
        sharedLoaded = false
        await ensureWatchlistLoaded()
        ElMessage.info('该政策已在关注台账中')
      } else {
        ElMessage.error(detail.message || '加入关注台账失败')
      }
    } else {
      ElMessage.error(typeof detail === 'string' ? detail : '加入关注台账失败')
    }
  } finally {
    claimingId.value = null
  }
}

onMounted(() => {
  sharedMounted += 1
  void ensureWatchlistLoaded()
})

onUnmounted(() => {
  sharedMounted = Math.max(0, sharedMounted - 1)
  if (sharedMounted === 0) {
    sharedLoaded = false
  }
})

function toggleBreakdown(key: string): void {
  expandedKeys.value[key] = !expandedKeys.value[key]
}

function tierTagType(tier: MatchRelevance): 'success' | 'warning' | 'info' {
  if (tier === 'strong') return 'success'
  if (tier === 'possible') return 'warning'
  return 'info'
}

function scoreDisplay(raw: string): string {
  const num = Number(raw)
  return Number.isFinite(num) ? num.toFixed(2) : raw
}

function daysUntil(deadline: string | null, asOf: string): number | null {
  if (!deadline) return null
  const d1 = Date.parse(`${deadline}T00:00:00`)
  const d0 = Date.parse(`${asOf}T00:00:00`)
  if (!Number.isFinite(d1) || !Number.isFinite(d0)) return null
  return Math.round((d1 - d0) / 86400000)
}

function windowBadgeText(item: MatchItem, asOf: string): string {
  if (item.window_closed) {
    return item.window_reason || '窗口已关闭'
  }
  if (!item.deadline) {
    return '现行有效 / 无固定截止日'
  }
  const left = daysUntil(item.deadline, asOf)
  if (left === 0) return `今日截止（${item.deadline}）`
  if (left !== null && left > 0 && left <= 30) return `即将截止 · 剩 ${left} 天（${item.deadline}）`
  return `截止 ${item.deadline}`
}

function windowBadgeType(item: MatchItem, asOf: string): 'danger' | 'warning' | 'success' | 'info' {
  if (item.window_closed) return 'info'
  if (!item.deadline) return 'success'
  const left = daysUntil(item.deadline, asOf)
  if (left !== null && left <= 7) return 'danger'
  if (left !== null && left <= 30) return 'warning'
  return 'success'
}

function safeExternalUrl(url: string | null): string | null {
  if (!url) return null
  const trimmed = url.trim()
  if (/^https?:\/\//i.test(trimmed)) return trimmed
  return null
}
</script>

<template>
  <section class="tier-section">
    <div class="tier-header">
      <div class="tier-title-row">
        <el-tag :type="tierTagType(tier)" effect="dark" size="small">{{ title }}</el-tag>
        <span class="tier-count">{{ items.length }} 条</span>
        <span class="tier-rule">{{ thresholdLabel }}</span>
      </div>
    </div>

    <div class="tier-list">
      <el-card
        v-for="item in items"
        :key="item.policy_id"
        shadow="never"
        class="policy-match-card"
        :class="{ 'is-closed': item.window_closed }"
      >
        <div class="card-head-row">
          <div class="card-main-info">
            <div class="title-line">
              <span class="policy-title">{{ cleanPolicyTitle(item.title) }}</span>
              <el-tag
                v-if="item.content_status === 'link_only'"
                type="warning"
                effect="plain"
                size="small"
              >
                {{ item.body_status_label || '正文待补充（仅外链）' }}
              </el-tag>
              <el-tag v-else type="success" effect="plain" size="small">有原文正文</el-tag>
            </div>

            <div class="meta-line">
              <span v-if="item.issuer">{{ item.issuer }}</span>
              <span v-if="item.document_no">文号：{{ item.document_no }}</span>
              <span>地区：{{ item.region_name || '未标注' }}</span>
              <span>类型：{{ item.policy_type || '未标注' }}</span>
            </div>
          </div>

          <div class="score-box">
            <div class="score-num" :class="tier">{{ scoreDisplay(item.score) }}</div>
            <div class="score-label">相关性分值</div>
          </div>
        </div>

        <div class="badge-strip">
          <el-tag :type="windowBadgeType(item, asOf)" size="small" effect="light">
            {{ windowBadgeText(item, asOf) }}
          </el-tag>
          <el-tag
            v-if="item.application_mode_hint"
            :type="item.application_mode_hint.includes('独立牵头') ? 'success' : 'primary'"
            size="small"
            effect="light"
          >
            {{ item.application_mode_hint }}
          </el-tag>
          <el-tag v-if="item.window_closed" type="info" size="small" effect="plain">
            关闭项封顶较低相关
          </el-tag>
          <el-tag
            v-for="kw in item.matched_keywords"
            :key="kw"
            size="small"
            effect="plain"
          >
            关键词：{{ kw }}
          </el-tag>
        </div>

        <ul class="reason-list">
          <li v-for="(reason, idx) in item.match_reasons" :key="idx">{{ reason }}</li>
        </ul>

        <div class="card-foot">
          <div class="foot-left">
            <el-button size="small" link type="primary" @click="toggleBreakdown(item.policy_id)">
              {{ expandedKeys[item.policy_id] ? '收起得分拆解' : '查看得分拆解' }}
            </el-button>
            <a
              v-if="safeExternalUrl(item.source_url)"
              :href="safeExternalUrl(item.source_url)!"
              target="_blank"
              rel="noopener noreferrer"
              class="source-link"
            >
              官方原文链接 ↗
            </a>
          </div>
          <div class="foot-right">
            <template v-if="claimedInfo(item.policy_id)">
              <el-tag
                :type="claimedInfo(item.policy_id)?.is_expired ? 'danger' : 'success'"
                size="small"
                effect="plain"
              >
                已在台账 · {{ claimedInfo(item.policy_id)?.status_label }}
              </el-tag>
              <router-link to="/watchlist" class="watch-link">查看台账 →</router-link>
            </template>
            <el-button
              v-else
              size="small"
              type="primary"
              plain
              :loading="claimingId === item.policy_id"
              @click="handleClaim(item)"
            >
              加入关注台账
            </el-button>
            <span v-if="item.content_status === 'link_only'" class="muted-hint">
              仅外链政策，不提供自动解读
            </span>
            <template v-else>
              <router-link
                :to="{ path: '/qa', query: { policy_id: item.policy_id } }"
                class="qa-link"
              >
                提问
              </router-link>
              <router-link
                :to="`/policies/${encodeURIComponent(item.policy_id)}`"
                class="detail-link"
              >
                查看详情 →
              </router-link>
            </template>
          </div>
        </div>

        <div v-if="expandedKeys[item.policy_id]" class="breakdown-grid">
          <div class="bd-item">
            <span class="bd-label">地区</span>
            <span class="bd-val">{{ scoreDisplay(item.score_breakdown.region) }}</span>
          </div>
          <div class="bd-item">
            <span class="bd-label">行业</span>
            <span class="bd-val">{{ scoreDisplay(item.score_breakdown.industry) }}</span>
          </div>
          <div class="bd-item">
            <span class="bd-label">政策类型</span>
            <span class="bd-val">{{ scoreDisplay(item.score_breakdown.policy_type) }}</span>
          </div>
          <div class="bd-item">
            <span class="bd-label">关键词</span>
            <span class="bd-val">{{ scoreDisplay(item.score_breakdown.keyword) }}</span>
          </div>
          <div class="bd-item">
            <span class="bd-label">时效</span>
            <span class="bd-val">{{ scoreDisplay(item.score_breakdown.timeliness) }}</span>
          </div>
          <div class="bd-item">
            <span class="bd-label">降档系数</span>
            <span class="bd-val">×{{ scoreDisplay(item.score_breakdown.decay) }}</span>
          </div>
        </div>
      </el-card>
    </div>
  </section>
</template>

<style scoped>
.tier-section {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.tier-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.tier-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.tier-count {
  font-size: 14px;
  font-weight: 700;
  color: var(--navy);
}

.tier-rule {
  font-size: 12px;
  color: var(--mut);
}

.tier-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.policy-match-card {
  border-radius: 12px;
  border: 1px solid var(--line);
}

.policy-match-card.is-closed {
  background: var(--el-fill-color-lighter);
  opacity: 0.9;
}

.card-head-row {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
}

.card-main-info {
  flex: 1;
  min-width: 0;
}

.title-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.policy-title {
  font-size: 15px;
  font-weight: 700;
  color: var(--navy);
  line-height: 1.45;
}

.meta-line {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 12.5px;
  color: var(--mut);
}

.score-box {
  flex-shrink: 0;
  text-align: center;
  padding: 6px 12px;
  border-radius: 10px;
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--line);
  min-width: 80px;
}

.score-num {
  font-size: 20px;
  font-weight: 800;
  line-height: 1.1;
}

.score-num.strong {
  color: var(--green);
}

.score-num.possible {
  color: var(--amber);
}

.score-num.low {
  color: var(--mut);
}

.score-label {
  margin-top: 2px;
  font-size: 11px;
  color: var(--mut);
}

.badge-strip {
  margin-top: 10px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.reason-list {
  margin: 10px 0 0;
  padding-left: 18px;
  font-size: 12.5px;
  color: var(--txt-sec);
  line-height: 1.65;
}

.card-foot {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.foot-left {
  display: flex;
  align-items: center;
  gap: 14px;
}

.source-link {
  font-size: 12.5px;
  color: var(--blue);
  text-decoration: none;
}

.source-link:hover {
  text-decoration: underline;
}

.muted-hint {
  font-size: 12px;
  color: #94a3b8;
}

.foot-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.watch-link {
  font-size: 12.5px;
  color: var(--green);
  font-weight: 600;
  text-decoration: none;
}

.watch-link:hover {
  text-decoration: underline;
}

.qa-link {
  font-size: 13px;
  font-weight: 600;
  color: var(--indigo, var(--blue));
  text-decoration: none;
}

.qa-link:hover {
  text-decoration: underline;
}

.detail-link {
  font-size: 13px;
  font-weight: 600;
  color: var(--blue);
  text-decoration: none;
}

.detail-link:hover {
  text-decoration: underline;
}

.breakdown-grid {
  margin-top: 10px;
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 8px;
}

.bd-item {
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 6px 8px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
}

.bd-label {
  font-size: 11px;
  color: var(--mut);
}

.bd-val {
  font-size: 13px;
  font-weight: 700;
  color: var(--navy);
}

@media (max-width: 900px) {
  .breakdown-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}
</style>
