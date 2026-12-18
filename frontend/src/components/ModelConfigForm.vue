<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { Hide, View } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus/es/components/message/index'
import { modelConfigApi } from '@/api'
import type { UserModelConfigOut } from '@/api/types'

const emit = defineEmits<{ (e: 'saved', value: UserModelConfigOut | null): void }>()

interface ModelPresetItem {
  key: string
  label: string
  provider_name: string
  base_url: string
  model_flash: string
  model_flagship: string
  supports_reasoning_effort: boolean
}

const MODEL_PRESETS: ModelPresetItem[] = [
  {
    key: 'inner',
    label: '公司内网网关（推荐）',
    provider_name: '公司内网 AI 网关',
    base_url: 'http://10.0.2.81:3000/v1',
    model_flash: 'DeepSeek-V4.1-Flash-1017',
    model_flagship: 'DeepSeek-V4.1-Flash-1017',
    supports_reasoning_effort: true,
  },
  {
    key: 'custom',
    label: '内网 OpenAI 兼容自定义',
    provider_name: '自定义内网服务',
    base_url: '',
    model_flash: '',
    model_flagship: '',
    supports_reasoning_effort: false,
  },
]

const loading = ref(false)
const testing = ref(false)
const saving = ref(false)
const deleting = ref(false)
const keyVisible = ref(false)
const selectedPresetKey = ref('inner')

const meta = reactive({
  configured: false,
  has_api_key: false,
  api_key_masked: '',
})

const form = reactive({
  provider_name: '公司内网 AI 网关',
  base_url: 'http://10.0.2.81:3000/v1',
  api_key: '',
  model_flash: 'DeepSeek-V4.1-Flash-1017',
  model_flagship: 'DeepSeek-V4.1-Flash-1017',
  supports_reasoning_effort: true,
  enabled: true,
  flash_prompt_price_per_m: null as number | null,
  flash_completion_price_per_m: null as number | null,
  flagship_prompt_price_per_m: null as number | null,
  flagship_completion_price_per_m: null as number | null,
})

function parseOptionalPrice(raw?: string | null): number | null {
  if (raw === null || raw === undefined || raw === '') return null
  const num = Number(raw)
  return Number.isFinite(num) && num >= 0 ? num : null
}

function validatePricePair(
  promptVal: number | null | undefined,
  completionVal: number | null | undefined,
  label: string,
): boolean {
  const hasIn = promptVal !== null && promptVal !== undefined
  const hasOut = completionVal !== null && completionVal !== undefined
  if (hasIn !== hasOut) {
    ElMessage.warning(`${label}的输入单价与输出单价须同时填写或同时留空`)
    return false
  }
  if (hasIn && (!Number.isFinite(promptVal) || promptVal < 0)) {
    ElMessage.warning(`${label}输入单价必须大于等于 0`)
    return false
  }
  if (hasOut && (!Number.isFinite(completionVal) || completionVal < 0)) {
    ElMessage.warning(`${label}输出单价必须大于等于 0`)
    return false
  }
  return true
}

function resetPriceFields(): void {
  form.flash_prompt_price_per_m = null
  form.flash_completion_price_per_m = null
  form.flagship_prompt_price_per_m = null
  form.flagship_completion_price_per_m = null
}

function handlePresetChange(presetKey: string): void {
  const found = MODEL_PRESETS.find((p) => p.key === presetKey)
  if (!found) return
  form.provider_name = found.provider_name
  form.base_url = found.base_url
  form.model_flash = found.model_flash
  form.model_flagship = found.model_flagship
  form.supports_reasoning_effort = found.supports_reasoning_effort
  resetPriceFields()
}

async function loadConfig(): Promise<void> {
  loading.value = true
  form.api_key = ''
  keyVisible.value = false
  try {
    const data = await modelConfigApi.getMyConfig()
    meta.configured = data.configured
    meta.has_api_key = data.has_api_key
    meta.api_key_masked = data.api_key_masked || ''
    if (data.configured) {
      form.provider_name = data.provider_name
      form.base_url = data.base_url
      form.model_flash = data.model_flash
      form.model_flagship = data.model_flagship
      form.supports_reasoning_effort = data.supports_reasoning_effort
      form.enabled = data.enabled
      form.flash_prompt_price_per_m = parseOptionalPrice(data.flash_prompt_price_per_m)
      form.flash_completion_price_per_m = parseOptionalPrice(data.flash_completion_price_per_m)
      form.flagship_prompt_price_per_m = parseOptionalPrice(data.flagship_prompt_price_per_m)
      form.flagship_completion_price_per_m = parseOptionalPrice(data.flagship_completion_price_per_m)
      const matched = MODEL_PRESETS.find((p) => p.base_url === data.base_url)
      selectedPresetKey.value = matched ? matched.key : 'custom'
    } else {
      selectedPresetKey.value = 'inner'
      handlePresetChange('inner')
      form.enabled = true
    }
  } catch (err: unknown) {
    const axiosErr = err as { response?: { data?: { detail?: string } }; message?: string }
    ElMessage.error(axiosErr?.response?.data?.detail || axiosErr?.message || '读取模型配置失败')
  } finally {
    loading.value = false
  }
}

async function handleTest(): Promise<void> {
  if (!form.base_url || !form.model_flash) {
    ElMessage.warning('请先填写接口地址与快速模型名称')
    return
  }
  if (!form.api_key && !meta.has_api_key) {
    ElMessage.warning('请输入 API Key 后再测试连接')
    return
  }
  if (!validatePricePair(form.flash_prompt_price_per_m, form.flash_completion_price_per_m, '快速模型')) {
    return
  }
  if (!validatePricePair(form.flagship_prompt_price_per_m, form.flagship_completion_price_per_m, '旗舰模型')) {
    return
  }
  testing.value = true
  try {
    const data = await modelConfigApi.testConnection({
      provider_name: form.provider_name,
      base_url: form.base_url,
      api_key: form.api_key || undefined,
      model_flash: form.model_flash,
      model_flagship: form.model_flagship || form.model_flash,
      supports_reasoning_effort: form.supports_reasoning_effort,
      flash_prompt_price_per_m: form.flash_prompt_price_per_m ?? null,
      flash_completion_price_per_m: form.flash_completion_price_per_m ?? null,
      flagship_prompt_price_per_m: form.flagship_prompt_price_per_m ?? null,
      flagship_completion_price_per_m: form.flagship_completion_price_per_m ?? null,
    })
    const tipText = data.message || `鉴权通过（${data.latency_ms}ms，模型：${data.model}）`
    if (data.model_matched === false) {
      ElMessage.warning(tipText)
    } else {
      ElMessage.success(tipText)
    }
  } catch (err: unknown) {
    const axiosErr = err as { response?: { data?: { detail?: string } }; message?: string }
    ElMessage.error(
      axiosErr?.response?.data?.detail || axiosErr?.message || '测试连接失败，请检查地址与 API Key',
    )
  } finally {
    testing.value = false
  }
}

async function handleSave(): Promise<void> {
  if (!form.provider_name || !form.base_url || !form.model_flash) {
    ElMessage.warning('请完整填写平台名称、接口地址与模型名称')
    return
  }
  if (!form.api_key && !meta.has_api_key) {
    ElMessage.warning('首次保存请输入有效的 API Key')
    return
  }
  if (!validatePricePair(form.flash_prompt_price_per_m, form.flash_completion_price_per_m, '快速模型')) {
    return
  }
  if (!validatePricePair(form.flagship_prompt_price_per_m, form.flagship_completion_price_per_m, '旗舰模型')) {
    return
  }
  saving.value = true
  try {
    const data = await modelConfigApi.saveMyConfig({
      provider_name: form.provider_name,
      base_url: form.base_url,
      api_key: form.api_key || undefined,
      model_flash: form.model_flash,
      model_flagship: form.model_flagship || form.model_flash,
      supports_reasoning_effort: form.supports_reasoning_effort,
      enabled: form.enabled,
      flash_prompt_price_per_m: form.flash_prompt_price_per_m ?? null,
      flash_completion_price_per_m: form.flash_completion_price_per_m ?? null,
      flagship_prompt_price_per_m: form.flagship_prompt_price_per_m ?? null,
      flagship_completion_price_per_m: form.flagship_completion_price_per_m ?? null,
    })
    meta.configured = data.configured
    meta.has_api_key = data.has_api_key
    meta.api_key_masked = data.api_key_masked || ''
    form.api_key = ''
    form.flash_prompt_price_per_m = parseOptionalPrice(data.flash_prompt_price_per_m)
    form.flash_completion_price_per_m = parseOptionalPrice(data.flash_completion_price_per_m)
    form.flagship_prompt_price_per_m = parseOptionalPrice(data.flagship_prompt_price_per_m)
    form.flagship_completion_price_per_m = parseOptionalPrice(data.flagship_completion_price_per_m)
    ElMessage.success('个人模型配置已保存')
    emit('saved', data)
  } catch (err: unknown) {
    const axiosErr = err as { response?: { data?: { detail?: string } }; message?: string }
    ElMessage.error(axiosErr?.response?.data?.detail || axiosErr?.message || '保存配置失败')
  } finally {
    saving.value = false
  }
}

async function handleDelete(): Promise<void> {
  deleting.value = true
  try {
    await modelConfigApi.deleteMyConfig()
    meta.configured = false
    meta.has_api_key = false
    meta.api_key_masked = ''
    form.api_key = ''
    resetPriceFields()
    emit('saved', null)
    ElMessage.success('已清除个人模型配置，恢复使用系统默认模型')
  } catch (err: unknown) {
    const axiosErr = err as { response?: { data?: { detail?: string } }; message?: string }
    ElMessage.error(axiosErr?.response?.data?.detail || axiosErr?.message || '清除配置失败')
  } finally {
    deleting.value = false
  }
}

onMounted(loadConfig)
</script>

<template>
  <div class="model-config-form" v-loading="loading">
    <el-alert type="info" :closable="false" show-icon class="inner-lock-alert">
      <template #title>
        模型仅允许连接公司内网端点。系统默认模型由 config/models.yaml + MODEL_ENV 决定；
        个人配置不能绕过 STRICT_INNER_MODEL_ONLY 内网锁。
      </template>
    </el-alert>

    <el-form :model="form" label-width="115px" label-position="left">
      <el-form-item label="预设模板">
        <el-select v-model="selectedPresetKey" style="width: 100%" @change="handlePresetChange">
          <el-option
            v-for="item in MODEL_PRESETS"
            :key="item.key"
            :label="item.label"
            :value="item.key"
          />
        </el-select>
      </el-form-item>

      <el-form-item label="平台名称" required>
        <el-input v-model.trim="form.provider_name" maxlength="64" />
      </el-form-item>

      <el-form-item label="接口地址" required>
        <el-input v-model.trim="form.base_url" placeholder="http://10.0.2.81:3000/v1" maxlength="256" />
      </el-form-item>

      <el-form-item label="API Key" :required="!meta.has_api_key">
        <el-input
          v-model.trim="form.api_key"
          type="text"
          :style="keyVisible ? undefined : { WebkitTextSecurity: 'disc' }"
          :placeholder="
            meta.has_api_key
              ? `已保存密钥（${meta.api_key_masked}），不修改请留空`
              : '请输入内网网关 Key（加密存储，不落明文）'
          "
          autocomplete="off"
          spellcheck="false"
        >
          <template #suffix>
            <el-icon class="key-toggle" @click="keyVisible = !keyVisible">
              <Hide v-if="keyVisible" />
              <View v-else />
            </el-icon>
          </template>
        </el-input>
      </el-form-item>

      <el-form-item label="快速模型" required>
        <el-input v-model.trim="form.model_flash" placeholder="DeepSeek-V4.1-Flash-1017" maxlength="128" />
        <div class="price-row">
          <span class="price-label">输入单价</span>
          <el-input-number
            v-model="form.flash_prompt_price_per_m"
            :min="0"
            :precision="4"
            :controls="false"
            :value-on-clear="null"
            placeholder="留空继承"
            class="price-input"
          />
          <span class="price-label">输出单价</span>
          <el-input-number
            v-model="form.flash_completion_price_per_m"
            :min="0"
            :precision="4"
            :controls="false"
            :value-on-clear="null"
            placeholder="留空继承"
            class="price-input"
          />
          <span class="price-unit">元 / 百万 Tokens（可选）</span>
        </div>
      </el-form-item>

      <el-form-item label="旗舰模型" required>
        <el-input v-model.trim="form.model_flagship" placeholder="DeepSeek-V4.1-Flash-1017" maxlength="128" />
        <div class="price-row">
          <span class="price-label">输入单价</span>
          <el-input-number
            v-model="form.flagship_prompt_price_per_m"
            :min="0"
            :precision="4"
            :controls="false"
            :value-on-clear="null"
            placeholder="留空继承"
            class="price-input"
          />
          <span class="price-label">输出单价</span>
          <el-input-number
            v-model="form.flagship_completion_price_per_m"
            :min="0"
            :precision="4"
            :controls="false"
            :value-on-clear="null"
            placeholder="留空继承"
            class="price-input"
          />
          <span class="price-unit">元 / 百万 Tokens（可选）</span>
        </div>
        <div class="price-hint">
          留空自动继承全局参考价或系统默认价；填写 0 表示内网免费算力；快速与旗舰同名时可只填一组。
        </div>
      </el-form-item>

      <el-form-item label="推理档位">
        <el-switch v-model="form.supports_reasoning_effort" />
        <span class="form-hint">开启后透传 reasoning_effort=low</span>
      </el-form-item>

      <el-form-item label="启用个人配置">
        <el-switch v-model="form.enabled" />
        <span class="form-hint">关闭或清除后回退系统默认模型</span>
      </el-form-item>
    </el-form>

    <div class="form-actions">
      <div class="left">
        <el-button :loading="testing" @click="handleTest">测试连接</el-button>
        <el-button
          v-if="meta.configured"
          type="danger"
          plain
          :loading="deleting"
          @click="handleDelete"
        >
          恢复系统默认
        </el-button>
      </div>
      <el-button type="primary" :loading="saving" @click="handleSave">保存配置</el-button>
    </div>
  </div>
</template>

<style scoped>
.model-config-form {
  max-width: 760px;
}

.inner-lock-alert {
  margin-bottom: 16px;
  border-radius: 10px;
}

.form-hint {
  margin-left: 10px;
  font-size: 12px;
  color: #909399;
}

.price-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
  margin-top: 8px;
}

.price-label {
  font-size: 12px;
  color: #606266;
  white-space: nowrap;
}

.price-input {
  width: 132px;
}

.price-unit {
  font-size: 12px;
  color: #909399;
  white-space: nowrap;
}

.price-hint {
  width: 100%;
  margin-top: 4px;
  font-size: 12px;
  line-height: 1.5;
  color: #909399;
}

.key-toggle {
  cursor: pointer;
  color: #a8abb2;
}

.key-toggle:hover {
  color: #409eff;
}

.form-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-top: 4px;
}

.form-actions .left {
  display: flex;
  gap: 8px;
}
</style>
