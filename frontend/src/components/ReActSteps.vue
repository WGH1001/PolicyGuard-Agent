<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { QaReactStep } from '@/api/types'

const props = withDefaults(
  defineProps<{
    steps: QaReactStep[]
    running?: boolean
    defaultExpanded?: boolean
  }>(),
  {
    running: false,
    defaultExpanded: false,
  },
)

const expanded = ref<boolean>(Boolean(props.running || props.defaultExpanded))

watch(
  () => props.running,
  (isRunning, wasRunning) => {
    if (isRunning) {
      expanded.value = true
    } else if (wasRunning && !isRunning) {
      expanded.value = false
    }
  },
)

const totalDurationMs = computed(() =>
  props.steps.reduce((acc, s) => acc + (Number(s.duration_ms) || 0), 0),
)

const headerText = computed(() => {
  const n = props.steps.length
  if (props.running) {
    return `正在执行工具检索与核验（已完成 ${n} 步）`
  }
  return `已完成 ${n} 步工具检索与核验 · ${expanded.value ? '收起过程' : '展开查看过程'}`
})

function toggleExpand(): void {
  expanded.value = !expanded.value
}
</script>

<template>
  <div v-if="steps.length > 0" class="react-steps" :class="{ 'is-running': running }">
    <button type="button" class="react-steps-toggle" @click="toggleExpand">
      <span class="toggle-left">
        <span class="status-dot" :class="{ pulsing: running }" />
        <span class="toggle-title">{{ headerText }}</span>
      </span>
      <span class="toggle-right">
        <span v-if="!running && totalDurationMs > 0" class="total-time">
          共 {{ totalDurationMs }}ms
        </span>
        <span class="toggle-arrow">{{ expanded ? '▾' : '▸' }}</span>
      </span>
    </button>

    <div v-show="expanded" class="react-steps-body">
      <div
        v-for="(step, idx) in steps"
        :key="`${step.round}-${idx}-${step.label}`"
        class="step-item"
      >
        <div class="step-head">
          <span class="step-round">第 {{ step.round }} 轮</span>
          <span class="step-label">{{ step.label }}</span>
          <el-tag
            :type="step.ok ? 'success' : 'warning'"
            size="small"
            effect="plain"
          >
            {{ step.ok ? '已核验' : '提示' }}
          </el-tag>
          <span class="step-time">{{ step.duration_ms }}ms</span>
        </div>
        <div v-if="step.summary" class="step-summary">{{ step.summary }}</div>
        <div
          v-if="step.observation_preview && step.observation_preview !== step.summary"
          class="step-preview"
        >
          {{ step.observation_preview }}
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.react-steps {
  margin: 0 0 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--bg);
  overflow: hidden;
}

.react-steps.is-running {
  border-color: var(--blue);
}

.react-steps-toggle {
  width: 100%;
  border: none;
  background: transparent;
  padding: 7px 10px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  cursor: pointer;
  color: var(--txt-sec);
  font-size: 12px;
  text-align: left;
}

.react-steps-toggle:hover {
  background: var(--header-pill-bg);
  color: var(--navy);
}

.toggle-left {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
}

.toggle-title {
  font-weight: 600;
}

.toggle-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
  color: var(--mut);
  font-size: 11.5px;
}

.status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--blue);
  flex-shrink: 0;
}

.status-dot.pulsing {
  animation: react-pulse 1.1s ease-in-out infinite;
}

@keyframes react-pulse {
  0%,
  100% {
    opacity: 1;
    transform: scale(1);
  }
  50% {
    opacity: 0.4;
    transform: scale(0.82);
  }
}

.react-steps-body {
  border-top: 1px dashed var(--line);
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  background: var(--card);
}

.step-item {
  padding-left: 8px;
  border-left: 2px solid var(--line);
}

.step-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
}

.step-round {
  font-size: 11px;
  color: var(--mut);
  background: var(--header-pill-bg);
  border: 1px solid var(--line);
  border-radius: 999px;
  padding: 0 6px;
  line-height: 1.5;
}

.step-label {
  font-weight: 700;
  color: var(--navy);
}

.step-time {
  margin-left: auto;
  font-size: 11px;
  color: var(--mut);
}

.step-summary {
  margin-top: 3px;
  font-size: 12px;
  color: var(--txt-sec);
  line-height: 1.45;
}

.step-preview {
  margin-top: 3px;
  font-size: 11.5px;
  color: var(--mut);
  line-height: 1.45;
  word-break: break-word;
}
</style>
