<template>
  <div class="metric-card card-surface">
    <div class="metric-head">
      <span class="metric-label">{{ title }}</span>
      <el-tooltip v-if="caliber" :content="caliber" placement="top" effect="dark">
        <el-icon class="tip-icon" :size="14"><QuestionFilled /></el-icon>
      </el-tooltip>
    </div>
    <div class="metric-value" :style="{ color: toneColor }">{{ display }}</div>
    <div v-if="subtitle" class="muted">{{ subtitle }}</div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { QuestionFilled } from '@element-plus/icons-vue'

const props = withDefaults(defineProps<{
  title: string
  value?: number | string | null
  display?: string
  caliber?: string
  subtitle?: string
  tone?: 'primary' | 'success' | 'warning' | 'danger'
}>(), { tone: 'primary', display: '' })

const TONE: Record<string, string> = {
  primary: 'var(--primary)',
  success: 'var(--success)',
  warning: 'var(--warning)',
  danger: 'var(--danger)',
}
const toneColor = computed(() => TONE[props.tone])
</script>

<style scoped>
.metric-card {
  padding: var(--space-4);
  min-width: 160px;
}
.metric-head {
  display: flex;
  align-items: center;
  gap: var(--space-1);
  margin-bottom: var(--space-2);
}
.metric-label { color: var(--text-secondary); font-size: var(--fs-aux); }
.tip-icon { color: var(--text-muted); cursor: help; }
.metric-value { font-size: 24px; font-weight: 600; line-height: 1.3; }
</style>
