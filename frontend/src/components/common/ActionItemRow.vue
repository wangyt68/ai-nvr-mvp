<template>
  <div class="action-item" :class="`state-${state}`">
    <span class="idx mono">{{ index }}</span>
    <div class="body">
      <div class="line">
        <code class="tool mono">{{ action.tool }}</code>
        <RiskBadge :level="action.risk_level" />
        <span v-if="state !== 'pending'" class="state-label">{{ stateLabel }}</span>
      </div>
      <div class="params mono">{{ formattedParams }}</div>
      <div v-if="action.impact_channel_count > 1" class="impact muted">
        影响 {{ action.impact_channel_count }} 路通道
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import RiskBadge from './RiskBadge.vue'
import type { ActionItem } from '@/types/api'

const props = withDefaults(defineProps<{
  action: ActionItem
  index: number
  state?: 'pending' | 'executing' | 'success' | 'failed' | 'not_executed'
}>(), { state: 'pending' })

const STATE_LABEL: Record<string, string> = {
  pending: '待确认',
  executing: '执行中',
  success: '✓ 成功',
  failed: '✗ 失败',
  not_executed: '○ 未执行',
}

const stateLabel = computed(() => STATE_LABEL[props.state])
const formattedParams = computed(() => {
  try {
    return JSON.stringify(props.action.params || {})
  } catch {
    return '{}'
  }
})
</script>

<style scoped>
.action-item {
  display: flex;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-3);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  background: var(--bg-surface);
  margin-bottom: var(--space-2);
}
.action-item.state-failed { border-color: var(--danger); background: var(--danger-soft); }
.action-item.state-executing { border-color: var(--primary); }
.action-item.state-not_executed { opacity: 0.65; }
.idx {
  color: var(--text-muted);
  min-width: 20px;
}
.body { flex: 1; min-width: 0; }
.line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
}
.tool { color: var(--text-primary); font-weight: 600; }
.params {
  color: var(--text-secondary);
  margin-top: var(--space-1);
  word-break: break-all;
  white-space: pre-wrap;
}
.impact { margin-top: 2px; }
.state-label { font-size: var(--fs-aux); color: var(--text-secondary); }
</style>
