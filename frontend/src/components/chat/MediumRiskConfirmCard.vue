<template>
  <div class="chat-card medium-card">
    <div class="card-head">
      <RiskBadge level="medium" />
      <span class="muted">中风险动作清单确认</span>
    </div>

    <div class="summary">
      {{ isBatch
        ? `将影响 ${affectedCount} 路通道，请确认后执行；执行后可一键撤销`
        : '将执行 1 项配置变更，执行后可一键撤销' }}
    </div>

    <ActionItemRow v-for="(action, idx) in card.actions" :key="idx" :action="action" :index="idx + 1" />

    <div v-if="diffItems.length" class="diff-block" aria-label="变更前后差异">
      <div class="diff-title">变更前后差异</div>
      <div v-for="(it, i) in diffItems" :key="i" class="diff-item">
        <div class="diff-channel">{{ it.channel_name }}（{{ it.channel_id }} 号通道）</div>
        <div v-for="(c, j) in it.changes" :key="j" class="diff-row">
          <span class="diff-label">{{ c.label }}</span>
          <span class="diff-before">{{ c.before }}</span>
          <span class="diff-arrow" aria-hidden="true">→</span>
          <span class="diff-after">{{ c.after }}</span>
        </div>
        <div v-if="!it.changes.length" class="diff-same muted">与当前配置一致，无变化</div>
      </div>
    </div>

    <div class="cancel-note muted" v-if="card.zero_side_effect_on_cancel">
      取消零副作用，不做任何更改
    </div>

    <div v-if="card.undo_available === false && card.undo_unavailable_reason" class="undo-warning">
      {{ E14_TEXT }}（{{ card.undo_unavailable_reason }}）
    </div>

    <div class="card-actions">
      <el-button type="warning" size="small" :loading="busy" @click="$emit('confirm', 'confirm')">
        确认执行
      </el-button>
      <el-button size="small" :disabled="busy" @click="$emit('confirm', 'cancel')">取消</el-button>
      <AuditedHint :audited="card.audited" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import RiskBadge from '@/components/common/RiskBadge.vue'
import ActionItemRow from '@/components/common/ActionItemRow.vue'
import AuditedHint from '@/components/common/AuditedHint.vue'
import type { ConfirmCard } from '@/types/api'
import { ERROR_PRESENTATION } from '@/utils/error-map'

const props = defineProps<{ card: ConfirmCard; busy?: boolean }>()
defineEmits<{ (e: 'confirm', action: 'confirm' | 'cancel'): void }>()

const E14_TEXT = ERROR_PRESENTATION.UNDO_UNAVAILABLE.title
const affectedCount = computed(() => {
  const fromActions = props.card.actions.reduce(
    (acc, a) => acc + (a.impact_channel_count || (a.target_channels?.length ?? 0)),
    0,
  )
  const unique = new Set(props.card.actions.flatMap((a) => a.target_channels || []))
  return Math.max(fromActions, unique.size)
})
const isBatch = computed(() => affectedCount.value > 1)
const diffItems = computed(() => {
  const d = props.card?.impact_diff
  return d && Array.isArray(d.items) ? d.items : []
})
</script>

<style scoped>
.chat-card {
  background: var(--bg-elevated);
  border: 1px solid var(--risk-medium);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
}
.card-head { display: flex; align-items: center; gap: var(--space-2); margin-bottom: var(--space-2); }
.summary { margin-bottom: var(--space-3); font-weight: 600; }
.cancel-note { margin-top: var(--space-2); }
.undo-warning { margin-top: var(--space-2); color: var(--warning); font-size: var(--fs-aux); }
.diff-block { margin-top: var(--space-3); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); padding: var(--space-2) var(--space-3); background: var(--bg-subtle, transparent); }
.diff-title { font-size: var(--fs-aux); font-weight: 600; margin-bottom: var(--space-1); }
.diff-item { padding: var(--space-1) 0; }
.diff-item + .diff-item { border-top: 1px dashed var(--border-subtle); }
.diff-channel { font-size: var(--fs-aux); color: var(--text-secondary); margin-bottom: 2px; }
.diff-row { display: flex; flex-wrap: wrap; align-items: baseline; gap: var(--space-2); font-size: var(--fs-aux); line-height: 1.7; }
.diff-label { min-width: 64px; color: var(--text-secondary); }
.diff-before { color: var(--text-secondary); text-decoration: line-through; }
.diff-arrow { color: var(--text-tertiary); }
.diff-after { font-weight: 600; }
.diff-same { font-size: var(--fs-aux); }
.card-actions { display: flex; align-items: center; gap: var(--space-2); margin-top: var(--space-3); }
</style>
