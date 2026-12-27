<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { selfCheckApi } from '@/api'
import type {
  SelfCheckAnswer,
  SelfCheckConditionItem,
  SelfCheckResponse,
  SelfCheckSummaryItem,
} from '@/api/types'

const props = defineProps<{
  policyId: string
}>()

const emit = defineEmits<{
  (e: 'locate', payload: { clause_seq: number | null; char_start: number | null; char_end: number | null; quote: string }): void
}>()

const router = useRouter()
const loading = ref(false)
const saving = ref(false)
const data = ref<SelfCheckResponse | null>(null)
const draftAnswers = ref<Record<string, SelfCheckAnswer>>({})
const noteText = ref('')
const notice = ref<{ kind: 'no_active' | 'unconfirmed' | 'error'; text: string } | null>(null)

function extractApiError(err: unknown): { status?: number; code?: string; message: string } {
  const anyErr = err as {
    response?: { status?: number; data?: { detail?: unknown } }
    message?: string
  }
  const status = anyErr?.response?.status
  const detail = anyErr?.response?.data?.detail
  if (detail && typeof detail === 'object') {
    const obj = detail as { code?: string; message?: string }
    return { status, code: obj.code, message: obj.message || '加载失败' }
  }
  return { status, message: anyErr?.message || '加载失败' }
}

function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null
  const trimmed = url.trim()
  return /^https?:\/\//i.test(trimmed) ? trimmed : null
}

function formatTime(iso?: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) {
    return iso.replace('T', ' ').slice(0, 16)
  }
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  const hh = String(d.getHours()).padStart(2, '0')
  const mi = String(d.getMinutes()).padStart(2, '0')
  return `${y}-${m}-${day} ${hh}:${mi}`
}

function clearAnswer(goldId: string): void {
  const next = { ...draftAnswers.value }
  delete next[goldId]
  draftAnswers.value = next
}

function locateItem(item: SelfCheckConditionItem | SelfCheckSummaryItem): void {
  emit('locate', {
    clause_seq: item.clause_seq,
    char_start: item.char_start,
    char_end: item.char_end,
    quote: item.quote,
  })
}

const currentNoItems = computed(() => data.value?.no_items || [])
const currentUncertainItems = computed(() => data.value?.uncertain_items || [])

async function loadSelfCheck(): Promise<void> {
  if (!props.policyId) return
  loading.value = true
  notice.value = null
  try {
    const res = await selfCheckApi.get(props.policyId)
    data.value = res
    draftAnswers.value = { ...(res.answers || {}) }
  } catch (err) {
    const parsed = extractApiError(err)
    data.value = null
    if (parsed.status === 404 && parsed.code === 'no_active_enterprise') {
      notice.value = {
        kind: 'no_active',
        text: '尚未激活主体画像。请先前往主体画像页创建或激活主体档案后，再使用适用条件自评清单。',
      }
    } else if (parsed.status === 409 && parsed.code === 'profile_not_confirmed') {
      notice.value = {
        kind: 'unconfirmed',
        text: '当前激活主体画像尚未人工确认。请先确认画像后再保存自评记录。',
      }
    } else {
      notice.value = { kind: 'error', text: parsed.message }
    }
  } finally {
    loading.value = false
  }
}

async function handleSave(): Promise<void> {
  if (!data.value?.has_conditions || saving.value) return
  saving.value = true
  try {
    const res = await selfCheckApi.submit(props.policyId, {
      answers: draftAnswers.value,
      note: noteText.value.trim() || null,
    })
    data.value = res
    draftAnswers.value = { ...(res.answers || {}) }
    noteText.value = ''
    ElMessage.success(`已保存自评记录（第 ${res.version_no || 1} 版），历史版本已保留`)
  } catch (err) {
    const parsed = extractApiError(err)
    ElMessage.error(parsed.message)
  } finally {
    saving.value = false
  }
}

watch(() => props.policyId, () => {
  void loadSelfCheck()
}, { immediate: true })
</script>

<template>
  <div class="self-check-panel">
    <div v-if="loading" class="sc-loading">正在加载适用条件自评清单…</div>

    <div v-else-if="notice" class="sc-notice">
      <el-alert
        :type="notice.kind === 'error' ? 'warning' : 'info'"
        show-icon
        :closable="false"
        :title="notice.text"
      />
      <div v-if="notice.kind === 'no_active' || notice.kind === 'unconfirmed'" class="notice-btn">
        <el-button type="primary" size="small" @click="router.push('/enterprises')">
          前往主体画像 →
        </el-button>
      </div>
    </div>

    <template v-else-if="data">
      <el-empty v-if="!data.has_conditions" :description="data.empty_message || '该政策暂无结构化适用条件清单'" />

      <template v-else>
        <div class="summary-strip">
          <div class="summary-meta">
            <span class="meta-title">缺项核对汇总（仅列「否」与「不确定」，不做打分或资格判断）</span>
            <div class="meta-tags">
              <el-tag type="danger" effect="light" size="small">否：{{ currentNoItems.length }} 项</el-tag>
              <el-tag type="warning" effect="light" size="small">不确定：{{ currentUncertainItems.length }} 项</el-tag>
              <el-tag v-if="data.version_no" type="info" effect="plain" size="small">
                当前第 {{ data.version_no }} 版（共保留 {{ data.history_count }} 条历史）
              </el-tag>
            </div>
          </div>
        </div>

        <div v-if="currentNoItems.length || currentUncertainItems.length" class="gap-box">
          <div v-for="gap in [...currentNoItems, ...currentUncertainItems]" :key="`${gap.status}-${gap.gold_id}`" class="gap-item">
            <div class="gap-head">
              <el-tag :type="gap.status === 'no' ? 'danger' : 'warning'" size="small" effect="dark">
                {{ gap.status === 'no' ? '否' : '不确定' }}
              </el-tag>
              <span v-if="gap.article_locator" class="locator-text">{{ gap.article_locator }}</span>
              <span v-else-if="gap.clause_no" class="locator-text">{{ gap.clause_no }}</span>
              <el-button link type="primary" size="small" @click="locateItem(gap)">定位原文 →</el-button>
              <a
                v-if="safeExternalUrl(gap.source_url)"
                :href="safeExternalUrl(gap.source_url)!"
                target="_blank"
                rel="noopener noreferrer"
                class="gap-link"
              >
                官方原文 ↗
              </a>
            </div>
            <p class="gap-quote">“{{ gap.quote }}”</p>
          </div>
        </div>

        <div class="cond-list">
          <div v-for="(item, idx) in data.items" :key="item.gold_id" class="cond-card">
            <div class="cond-top">
              <div class="cond-index">
                <el-tag size="small" effect="plain">条件 {{ idx + 1 }}</el-tag>
                <span v-if="item.article_locator" class="locator-text">{{ item.article_locator }}</span>
                <span v-else-if="item.clause_no" class="locator-text">{{ item.clause_no }}</span>
                <el-tag v-if="item.threshold_raw" type="info" size="small" effect="plain">
                  参考值：{{ item.threshold_raw }}{{ item.threshold_unit || '' }}
                </el-tag>
              </div>
              <el-button link type="primary" size="small" @click="locateItem(item)">定位原文</el-button>
            </div>

            <p class="cond-quote">{{ item.quote }}</p>
            <p v-if="item.label_note" class="cond-note">说明：{{ item.label_note }}</p>

            <div class="cond-actions">
              <el-radio-group v-model="draftAnswers[item.gold_id]" size="small">
                <el-radio-button value="yes">是</el-radio-button>
                <el-radio-button value="no">否</el-radio-button>
                <el-radio-button value="uncertain">不确定</el-radio-button>
              </el-radio-group>
              <el-button
                v-if="draftAnswers[item.gold_id]"
                link
                size="small"
                @click="clearAnswer(item.gold_id)"
              >
                撤回本项
              </el-button>
            </div>
          </div>
        </div>

        <div class="submit-bar">
          <el-input
            v-model="noteText"
            placeholder="可选备注（如：待核实近三年研发台账）"
            style="max-width: 380px"
            clearable
          />
          <el-button type="primary" :loading="saving" @click="handleSave">
            保存自评快照（新增历史版本）
          </el-button>
        </div>

        <div v-if="data.versions.length" class="history-box">
          <div class="history-title">历史记录（只追加，不覆盖）</div>
          <ul class="history-list">
            <li v-for="ver in data.versions" :key="ver.id">
              <span class="ver-badge">第 {{ ver.version_no }} 版</span>
              <span>否 {{ ver.no_count }} 项 · 不确定 {{ ver.uncertain_count }} 项</span>
              <span v-if="ver.created_at" class="ver-time">{{ formatTime(ver.created_at) }}</span>
              <span v-if="ver.note" class="ver-note">（{{ ver.note }}）</span>
            </li>
          </ul>
        </div>
      </template>

      <el-alert
        type="info"
        :closable="false"
        show-icon
        class="sc-disclaimer"
        :title="data.disclaimer"
      />
    </template>
  </div>
</template>

<style scoped>
.self-check-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.sc-loading {
  padding: 24px;
  text-align: center;
  color: var(--mut);
  font-size: 13px;
}

.notice-btn {
  margin-top: 10px;
}

.summary-strip {
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--line);
}

.summary-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.meta-title {
  font-size: 13px;
  font-weight: 700;
  color: var(--navy);
}

.meta-tags {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.gap-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--red);
  background: var(--red-soft);
}

.gap-item {
  border-bottom: 1px dashed #fca5a5;
  padding-bottom: 8px;
}

.gap-item:last-child {
  border-bottom: none;
  padding-bottom: 0;
}

.gap-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.gap-quote {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--txt);
  line-height: 1.6;
}

.gap-link {
  font-size: 12px;
  color: var(--blue);
  text-decoration: none;
}

.cond-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.cond-card {
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 12px 14px;
  background: var(--card);
}

.cond-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.cond-index {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.locator-text {
  font-size: 12px;
  color: var(--mut);
}

.cond-quote {
  margin: 8px 0 4px;
  font-size: 13.5px;
  line-height: 1.65;
  color: var(--txt);
}

.cond-note {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--mut);
  line-height: 1.5;
}

.cond-actions {
  margin-top: 10px;
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.submit-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding-top: 6px;
}

.history-box {
  padding: 10px 14px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: var(--el-fill-color-lighter);
}

.history-title {
  font-size: 12.5px;
  font-weight: 700;
  color: var(--navy);
  margin-bottom: 6px;
}

.history-list {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
  color: var(--txt-sec);
  line-height: 1.7;
}

.ver-badge {
  font-weight: 700;
  color: var(--navy);
  margin-right: 6px;
}

.ver-time,
.ver-note {
  margin-left: 6px;
  color: var(--mut);
}

.sc-disclaimer {
  margin-top: 4px;
  border-radius: 10px;
}
</style>
