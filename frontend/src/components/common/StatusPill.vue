<template>
  <span class="status-pill" :style="{ color: cfg.color, backgroundColor: cfg.bg, borderColor: cfg.color }">
    <span class="dot" aria-hidden="true" />
    {{ cfg.label }}
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  /** online/offline/pending/acknowledged/ignored/human/ai/success/failed/rejected/blocked/cancelled/undone/active/disabled */
  status: string
}>()

const MAP: Record<string, { label: string; color: string; bg: string }> = {
  online: { label: '在线', color: 'var(--success)', bg: 'var(--success-soft)' },
  offline: { label: '离线', color: 'var(--neutral)', bg: 'var(--neutral-soft)' },
  pending: { label: '待处理', color: 'var(--warning)', bg: 'var(--warning-soft)' },
  acknowledged: { label: '已确认', color: 'var(--success)', bg: 'var(--success-soft)' },
  ignored: { label: '已忽略', color: 'var(--neutral)', bg: 'var(--neutral-soft)' },
  human: { label: '人工', color: 'var(--info)', bg: 'var(--info-soft)' },
  ai: { label: 'AI', color: 'var(--primary)', bg: 'var(--primary-soft)' },
  success: { label: '成功', color: 'var(--success)', bg: 'var(--success-soft)' },
  failed: { label: '失败', color: 'var(--danger)', bg: 'var(--danger-soft)' },
  rejected: { label: '拒绝', color: 'var(--danger)', bg: 'var(--danger-soft)' },
  blocked: { label: '拦截', color: 'var(--danger)', bg: 'var(--danger-soft)' },
  cancelled: { label: '二次确认取消', color: 'var(--warning)', bg: 'var(--warning-soft)' },
  undone: { label: '已撤销', color: 'var(--warning)', bg: 'var(--warning-soft)' },
  active: { label: '启用', color: 'var(--success)', bg: 'var(--success-soft)' },
  disabled: { label: '停用', color: 'var(--neutral)', bg: 'var(--neutral-soft)' },
  conflict: { label: '冲突', color: 'var(--danger)', bg: 'var(--danger-soft)' },
}

const cfg = computed(() => MAP[props.status] || {
  label: props.status,
  color: 'var(--text-secondary)',
  bg: 'var(--neutral-soft)',
})
</script>

<style scoped>
.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border: 1px solid;
  border-radius: var(--radius-pill);
  font-size: var(--fs-aux);
  line-height: 1.5;
  white-space: nowrap;
}
.dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}
</style>
