<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { handoutApi } from '@/api'
import type { HandoutAvailableItem, HandoutResponse } from '@/api/types'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const loadingList = ref(false)
const loadingHandout = ref(false)
const availableItems = ref<HandoutAvailableItem[]>([])
const selectedPolicyId = ref('')
const selectedAvailableId = computed(() =>
  availableItems.value.some((it) => it.policy_id === selectedPolicyId.value)
    ? selectedPolicyId.value
    : '',
)
const handout = ref<HandoutResponse | null>(null)
const errorCode = ref('')
const errorMessage = ref('')

const STATUS_LABELS: Record<string, string> = {
  active: '现行有效',
  closed: '已关闭/失效',
  expired: '已过期',
  superseded: '已被替代',
  revoked: '已废止',
}

function formatNowWatermark(rawIso?: string | null): string {
  const dt = rawIso ? new Date(rawIso) : new Date()
  if (Number.isNaN(dt.getTime())) return ''
  const y = dt.getFullYear()
  const m = String(dt.getMonth() + 1).padStart(2, '0')
  const d = String(dt.getDate()).padStart(2, '0')
  const hh = String(dt.getHours()).padStart(2, '0')
  const mm = String(dt.getMinutes()).padStart(2, '0')
  return `${y}-${m}-${d} ${hh}:${mm}`
}

const watermarkText = computed(() => {
  const entName = handout.value?.enterprise.name || '策衡预审'
  const userName = authStore.user?.display_name || authStore.user?.username || '用户'
  const ts = formatNowWatermark(handout.value?.generated_at)
  return `${entName} · ${userName} · ${ts}`
})

const watermarkTiles = computed(() => Array.from({ length: 18 }, (_, i) => i))

const dedupedCitations = computed(() => {
  const raw = handout.value?.citations || []
  const seen = new Set<string>()
  const out: typeof raw = []
  for (const c of raw) {
    const key = `${c.clause_no || ''}::${c.quote || ''}`
    if (seen.has(key)) continue
    seen.add(key)
    out.push(c)
    if (out.length >= 8) break
  }
  return out
})

function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null
  const trimmed = url.trim()
  return /^https?:\/\//i.test(trimmed) ? trimmed : null
}

function extractError(err: unknown, fallback: string): { code: string; message: string } {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (detail && typeof detail === 'object') {
    const obj = detail as { code?: string; message?: string }
    return { code: obj.code || '', message: obj.message || fallback }
  }
  if (typeof detail === 'string' && detail.trim()) return { code: '', message: detail }
  return { code: '', message: fallback }
}

async function fetchHandout(pid: string): Promise<void> {
  if (!pid) {
    handout.value = null
    return
  }
  loadingHandout.value = true
  errorCode.value = ''
  errorMessage.value = ''
  try {
    handout.value = await handoutApi.get(pid)
  } catch (err) {
    handout.value = null
    const parsed = extractError(err, '加载一页纸速递失败')
    errorCode.value = parsed.code
    errorMessage.value = parsed.message
  } finally {
    loadingHandout.value = false
  }
}

async function fetchAvailable(): Promise<void> {
  loadingList.value = true
  errorCode.value = ''
  errorMessage.value = ''
  try {
    const res = await handoutApi.available()
    availableItems.value = res.items || []
    const qPid = typeof route.query.policy_id === 'string' ? route.query.policy_id.trim() : ''
    if (qPid) {
      selectedPolicyId.value = qPid
      await fetchHandout(qPid)
    } else if (availableItems.value.length > 0) {
      selectedPolicyId.value = availableItems.value[0].policy_id
      await fetchHandout(selectedPolicyId.value)
    } else {
      selectedPolicyId.value = ''
      handout.value = null
    }
  } catch (err) {
    availableItems.value = []
    handout.value = null
    const parsed = extractError(err, '加载可导出速递列表失败')
    errorCode.value = parsed.code
    errorMessage.value = parsed.message
  } finally {
    loadingList.value = false
  }
}

function handlePolicyChange(val: string): void {
  if (!val) return
  void router.replace({ path: '/handout', query: { policy_id: val } })
  void fetchHandout(val)
}

function handlePrint(): void {
  if (!handout.value || handout.value.status !== 'published') {
    ElMessage.warning('仅已发布解读支持打印一页纸速递')
    return
  }
  window.print()
}

watch(
  () => route.query.policy_id,
  (val) => {
    const nextPid = typeof val === 'string' ? val.trim() : ''
    if (nextPid && nextPid !== selectedPolicyId.value) {
      selectedPolicyId.value = nextPid
      void fetchHandout(nextPid)
    }
  },
)

onMounted(() => {
  void fetchAvailable()
})
</script>

<template>
  <div class="handout-page">
    <div class="page-head no-print">
      <div>
        <h2>一页纸政策速递</h2>
        <p>仅压缩展示已通过引用核验并发布的政策解读，支持防伪倾斜水印、离线原文二维码与 A4 单页打印。</p>
      </div>
      <div class="head-actions">
        <el-select
          :model-value="selectedAvailableId"
          size="small"
          filterable
          placeholder="选择已发布解读政策"
          style="width: 300px"
          :loading="loadingList"
          @change="handlePolicyChange"
        >
          <el-option
            v-for="item in availableItems"
            :key="item.policy_id"
            :label="item.title"
            :value="item.policy_id"
          />
        </el-select>
        <el-button
          type="primary"
          size="small"
          :disabled="!handout || handout.status !== 'published'"
          @click="handlePrint"
        >
          打印 / 另存 A4 PDF
        </el-button>
      </div>
    </div>

    <div class="batch-export-guide no-print">
      <span>需要一次导出本企业全部有效政策？</span>
      <el-button link type="primary" size="small" @click="router.push('/matches')">
        前往批量导出 →
      </el-button>
    </div>

    <!-- 无激活 / 未确认画像引导 -->
    <el-card v-if="!loadingList && errorCode === 'no_active_enterprise'" shadow="never" class="state-card no-print">
      <el-empty description="尚未激活任何企业画像，请先建立并激活企业后再预览一页纸速递。">
        <el-button type="primary" @click="router.push('/enterprises')">前往企业画像</el-button>
      </el-empty>
    </el-card>

    <el-card v-else-if="!loadingList && errorCode === 'profile_not_confirmed'" shadow="never" class="state-card no-print">
      <el-empty description="当前激活企业画像尚未完成确认，请先确认后再预览一页纸速递。">
        <el-button type="primary" @click="router.push('/enterprises')">前往确认画像</el-button>
      </el-empty>
    </el-card>

    <el-alert
      v-else-if="errorMessage"
      type="error"
      show-icon
      :closable="false"
      class="no-print"
      :title="errorMessage"
    />

    <!-- absent 状态：严禁拼凑 -->
    <el-card
      v-else-if="handout && handout.status === 'absent'"
      v-loading="loadingHandout"
      shadow="never"
      class="state-card no-print"
    >
      <el-empty :description="handout.message || '暂无已发布解读，请先前往政策详情页生成并完成核验'">
        <div class="absent-meta">
          <strong>{{ handout.policy.title }}</strong>
          <el-tag v-if="handout.absent_reason === 'link_only'" type="warning" size="small" effect="plain">
            正文待补充（仅外链）
          </el-tag>
          <el-tag v-else-if="handout.absent_reason === 'pending_review'" type="warning" size="small" effect="plain">
            待人工复核
          </el-tag>
        </div>
        <div class="absent-actions">
          <el-button
            v-if="handout.absent_reason !== 'link_only'"
            type="primary"
            @click="router.push(`/policies/${encodeURIComponent(handout.policy.policy_id)}`)"
          >
            前往政策详情页生成 / 核验
          </el-button>
          <a
            v-if="safeExternalUrl(handout.policy.source_url)"
            :href="safeExternalUrl(handout.policy.source_url)!"
            target="_blank"
            rel="noopener noreferrer"
            class="ext-btn"
          >
            打开官方原文 ↗
          </a>
        </div>
      </el-empty>
    </el-card>

    <!-- 当前企业下暂无任何已发布解读 -->
    <el-card
      v-else-if="!loadingList && !loadingHandout && !selectedPolicyId"
      shadow="never"
      class="state-card no-print"
    >
      <el-empty description="当前企业下暂无已审核发布的五段式解读，请先从「匹配结果」进入政策详情生成并发布。">
        <el-button type="primary" @click="router.push('/matches')">前往政策匹配雷达</el-button>
        <el-button @click="router.push('/policies')">浏览政策库</el-button>
      </el-empty>
    </el-card>

    <!-- A4 一页纸正文（带倾斜水印 + 离线二维码） -->
    <div v-else-if="handout && handout.status === 'published'" v-loading="loadingHandout" class="a4-wrap">
      <article class="a4-sheet">
        <div class="watermark-layer" aria-hidden="true">
          <span v-for="idx in watermarkTiles" :key="idx" class="watermark-tile">
            {{ watermarkText }}
          </span>
        </div>

        <header class="sheet-header">
          <div class="sheet-brand">
            <div class="brand-line">
              <span class="mini-logo">策</span>
              <span class="brand-name">策衡 · 一页纸政策预审速递</span>
            </div>
            <h1 class="sheet-title">{{ handout.policy.title }}</h1>
            <div class="header-tags">
              <span class="sheet-badge" :class="handout.policy.is_non_active ? 'danger' : 'ok'">
                {{ STATUS_LABELS[handout.policy.status] || handout.policy.status }}
                <template v-if="handout.policy.status_marker"> · {{ handout.policy.status_marker }}</template>
              </span>
              <span v-if="handout.policy.region_name" class="sheet-badge plain">{{ handout.policy.region_name }}</span>
              <span v-if="handout.policy.policy_type" class="sheet-badge plain">{{ handout.policy.policy_type }}</span>
            </div>
            <div class="meta-strip">
              <span v-if="handout.policy.issuer">发文机关：{{ handout.policy.issuer }}</span>
              <span v-if="handout.policy.document_no">文号：{{ handout.policy.document_no }}</span>
              <span v-if="handout.policy.published_at">发布：{{ handout.policy.published_at }}</span>
              <span v-if="handout.policy.effective_from">生效：{{ handout.policy.effective_from }}</span>
              <span v-if="handout.policy.effective_to">失效：{{ handout.policy.effective_to }}</span>
              <span v-if="handout.policy.deadline">截止：{{ handout.policy.deadline }}</span>
            </div>
          </div>

          <div class="qr-box">
            <img
              v-if="handout.qr_data_uri"
              :src="handout.qr_data_uri"
              alt="官方原文二维码"
              class="qr-img"
            />
            <div v-else class="qr-fallback">暂无可用二维码</div>
            <div class="qr-caption">扫码直达官方原文</div>
          </div>
        </header>

        <section class="ent-strip">
          <div class="ent-item"><span class="k">面向企业：</span><strong>{{ handout.enterprise.name }}</strong></div>
          <div v-if="handout.enterprise.region_name" class="ent-item">
            <span class="k">所在地区：</span>{{ handout.enterprise.region_name }}
          </div>
          <div v-if="handout.enterprise.industry_name" class="ent-item">
            <span class="k">所属行业：</span>{{ handout.enterprise.industry_name }}
          </div>
          <div v-if="handout.enterprise.scale" class="ent-item">
            <span class="k">企业规模：</span>{{ handout.enterprise.scale }}
          </div>
          <div v-if="handout.enterprise.qualifications.length" class="ent-item ent-wide">
            <span class="k">已有资质：</span>{{ handout.enterprise.qualifications.join('、') }}
          </div>
        </section>

        <section class="sections-grid">
          <div v-for="sec in handout.sections" :key="sec.section" class="sec-box">
            <h3>{{ sec.section }}</h3>
            <p>{{ sec.content || '—' }}</p>
          </div>
        </section>

        <section v-if="handout.self_check && (handout.self_check.no_items.length || handout.self_check.uncertain_items.length)" class="gaps-box">
          <h3>自评待补项摘要（第 {{ handout.self_check.version_no }} 版，仅列「否」与「不确定」）</h3>
          <div class="gaps-list">
            <div v-for="(it, idx) in handout.self_check.no_items" :key="`no-${idx}`" class="gap-row">
              <span class="gap-pill no">否</span>
              <span class="gap-loc">{{ it.article_locator }}</span>
              <span class="gap-txt">{{ it.quote }}</span>
            </div>
            <div v-for="(it, idx) in handout.self_check.uncertain_items" :key="`unc-${idx}`" class="gap-row">
              <span class="gap-pill unc">不确定</span>
              <span class="gap-loc">{{ it.article_locator }}</span>
              <span class="gap-txt">{{ it.quote }}</span>
            </div>
          </div>
        </section>

        <section v-if="dedupedCitations.length" class="cites-box">
          <h3>核验原文出处摘录</h3>
          <div class="cite-items">
            <div v-for="(c, idx) in dedupedCitations" :key="idx" class="cite-row">
              <span class="cite-tag">{{ c.clause_no }}<template v-if="c.status_marker"> {{ c.status_marker }}</template></span>
              <span class="cite-quote">「{{ c.quote }}」</span>
            </div>
          </div>
        </section>

        <footer class="sheet-footer">
          <div class="disclaimer-line">{{ handout.disclaimer }}</div>
          <div class="footer-meta">
            <span v-if="handout.published_at">解读发布于：{{ handout.published_at.replace('T', ' ').slice(0, 16) }}</span>
            <span>生成于：{{ formatNowWatermark(handout.generated_at) }}</span>
          </div>
        </footer>
      </article>
    </div>
  </div>
</template>

<style scoped>
.handout-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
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
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.state-card {
  border-radius: 12px;
}

.absent-meta {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  margin-bottom: 12px;
  color: var(--navy);
}

.absent-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
}

.ext-btn {
  display: inline-block;
  padding: 7px 14px;
  border-radius: 8px;
  border: 1px solid #bfdbfe;
  background: #eff6ff;
  color: var(--blue);
  font-size: 13px;
  text-decoration: none;
  font-weight: 600;
}

.a4-wrap {
  display: flex;
  justify-content: center;
  padding: 6px 0 18px;
}

.a4-sheet {
  position: relative;
  width: 210mm;
  min-height: 297mm;
  background: #ffffff;
  border: 1px solid #cbd5e1;
  box-shadow: 0 10px 30px rgba(15, 23, 42, 0.08);
  padding: 12mm 13mm;
  box-sizing: border-box;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  gap: 10px;
  color: #0f172a;
}

.watermark-layer {
  position: absolute;
  top: 108px;
  right: -40px;
  bottom: -40px;
  left: -40px;
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  align-content: space-around;
  justify-items: center;
  pointer-events: none;
  z-index: 1;
  overflow: hidden;
}

.watermark-tile {
  transform: rotate(-24deg);
  font-size: 11px;
  font-weight: 600;
  color: rgba(15, 23, 42, 0.035);
  white-space: nowrap;
  user-select: none;
}

.sheet-header,
.ent-strip,
.sections-grid,
.gaps-box,
.cites-box,
.sheet-footer {
  position: relative;
  z-index: 2;
}

.sheet-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 14px;
  padding-bottom: 10px;
  border-bottom: 2px solid #0f172a;
}

.sheet-brand {
  flex: 1;
  min-width: 0;
}

.brand-line {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 6px;
}

.mini-logo {
  width: 18px;
  height: 18px;
  border-radius: 4px;
  background: #1d4ed8;
  color: #fff;
  font-size: 11px;
  font-weight: 800;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.brand-name {
  font-size: 11.5px;
  font-weight: 700;
  color: #1e3a8a;
  letter-spacing: 0.4px;
}

.sheet-title {
  margin: 0;
  font-size: 17px;
  line-height: 1.35;
  color: #0f172a;
}

.header-tags {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.sheet-badge {
  font-size: 10.5px;
  padding: 1px 7px;
  border-radius: 4px;
  font-weight: 600;
}

.sheet-badge.ok {
  background: #dcfce7;
  color: #166534;
}

.sheet-badge.danger {
  background: #fee2e2;
  color: #991b1b;
}

.sheet-badge.plain {
  background: #f1f5f9;
  color: #334155;
}

.meta-strip {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  font-size: 10.5px;
  color: #475569;
}

.qr-box {
  flex-shrink: 0;
  width: 82px;
  text-align: center;
}

.qr-img {
  width: 76px;
  height: 76px;
  display: block;
  margin: 0 auto;
  border: 1px solid #e2e8f0;
  border-radius: 4px;
}

.qr-fallback {
  width: 76px;
  height: 76px;
  border: 1px dashed #cbd5e1;
  border-radius: 4px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 9px;
  color: #94a3b8;
  margin: 0 auto;
}

.qr-caption {
  margin-top: 3px;
  font-size: 9px;
  color: #64748b;
}

.ent-strip {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 4px 12px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 6px 10px;
  font-size: 11px;
  color: #334155;
}

.ent-item.ent-wide {
  grid-column: 1 / -1;
}

.ent-item .k {
  color: #64748b;
}

.sections-grid {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.sec-box {
  border: none;
  border-bottom: 1px solid #e2e8f0;
  border-left: 2.5px solid #1d4ed8;
  border-radius: 0;
  padding: 3px 0 4px 8px;
  background: transparent;
}

.sec-box:last-child {
  border-bottom: none;
  padding-bottom: 0;
}

.sec-box h3 {
  margin: 0 0 3px;
  font-size: 11.5px;
  color: #1e3a8a;
}

.sec-box p {
  margin: 0;
  font-size: 10.5px;
  line-height: 1.5;
  color: #1e293b;
  white-space: pre-wrap;
}

.gaps-box,
.cites-box {
  border: 1px solid #e2e8f0;
  border-radius: 5px;
  padding: 6px 10px;
  background: rgba(248, 250, 252, 0.92);
}

.gaps-box h3,
.cites-box h3 {
  margin: 0 0 4px;
  font-size: 11px;
  color: #0f172a;
}

.gaps-list,
.cite-items {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.gap-row,
.cite-row {
  font-size: 9.5px;
  line-height: 1.4;
  color: #334155;
}

.gap-pill {
  display: inline-block;
  padding: 0 5px;
  border-radius: 3px;
  font-weight: 700;
  margin-right: 4px;
}

.gap-pill.no {
  background: #fee2e2;
  color: #991b1b;
}

.gap-pill.unc {
  background: #fef3c7;
  color: #92400e;
}

.gap-loc,
.cite-tag {
  font-weight: 700;
  color: #1e3a8a;
  margin-right: 4px;
}

.sheet-footer {
  margin-top: auto;
  padding-top: 8px;
  border-top: 1px solid #cbd5e1;
}

.disclaimer-line {
  font-size: 9.5px;
  color: #475569;
  font-weight: 600;
}

.batch-export-guide {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 14px;
  border-radius: 8px;
  background: var(--surface-muted, #f8fafc);
  border: 1px solid var(--border, #e2e8f0);
  font-size: 13px;
  color: var(--ink-muted, #475569);
}

.footer-meta {
  margin-top: 3px;
  display: flex;
  justify-content: space-between;
  font-size: 9px;
  color: #94a3b8;
}

@page {
  size: A4 portrait;
  margin: 12mm;
}

@media print {
  .no-print {
    display: none !important;
  }

  .a4-wrap {
    padding: 0 !important;
    margin: 0 !important;
    display: block !important;
  }

  .a4-sheet {
    width: 100% !important;
    min-height: auto !important;
    border: none !important;
    box-shadow: none !important;
    padding: 0 !important;
    margin: 0 !important;
  }
}
</style>
