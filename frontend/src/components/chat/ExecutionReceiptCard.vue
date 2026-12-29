<template>
  <div class="chat-card receipt-card" :class="hasFailure ? 'has-failure' : 'all-success'">
    <!-- 操作结果摘要：回执的口述层（独立于回执明细，矛盾时以回执为准） -->
    <div
      v-if="summaryText"
      class="summary-block"
      :class="{ 'is-pending': resultSummary?.status === 'pending' }"
      aria-live="polite"
    >
      <p
        :key="summaryText"
        class="summary-text"
        :class="{ clamped: isLongSummary && !summaryExpanded }"
      >{{ summaryText }}</p>
      <div class="summary-meta">
        <span class="summary-icon" aria-hidden="true">✦</span>
        <span
          class="summary-badge"
          :class="{ llm: resultSummary?.mode === 'llm' }"
          :title="resultSummary?.notice || ''"
        >
          {{ resultSummary?.mode === 'llm' ? 'AI 摘要 · 以回执为准' : '自动摘要 · 以回执为准' }}
        </span>
        <span v-if="resultSummary?.status === 'unavailable'" class="summary-fallback">AI 改写未完成，已保留系统结论</span>
        <span v-if="resultSummary?.status === 'pending'" class="summary-pending">
          <span class="mini-spinner" aria-hidden="true" /> 正在整理说明…
        </span>
        <button
          v-if="isLongSummary"
          type="button"
          class="summary-toggle"
          @click="summaryExpanded = !summaryExpanded"
        >{{ summaryExpanded ? '收起' : '展开' }}</button>
      </div>
    </div>

    <div class="card-head">
      <span class="head-icon" aria-hidden="true">{{ hasFailure ? '⚠' : '✓' }}</span>
      <strong>{{ headline }}</strong>
      <AuditedHint :audited="audited" />
    </div>

    <!-- 失败项置顶或错误色突出，携带具体原因（禁止统一「系统繁忙」FR-17 / E-10） -->
    <div class="receipt-list">
      <div
        v-for="r in sortedReceipts"
        :key="`${r.action_index}-${r.tool}`"
        class="receipt-row"
        :class="`result-${r.result}`"
      >
        <span class="receipt-icon" aria-hidden="true">{{ RECEIPT_PRESENTATION[r.result]?.icon || '·' }}</span>
        <span class="idx mono">{{ r.action_index + 1 }}</span>
        <code class="tool mono">{{ r.tool }}</code>
        <span class="result-label">{{ RECEIPT_PRESENTATION[r.result]?.label || r.result }}</span>
        <span v-if="r.message" class="reason">{{ r.message }}</span>
        <div v-if="r.suggestion" class="suggestion">建议：{{ r.suggestion }}</div>
      </div>
    </div>

    <div class="card-actions">
      <el-button v-if="hasFailure" type="warning" size="small" @click="$emit('retry')">重试（重发指令）</el-button>
      <el-tooltip
        v-if="!undoAvailable && undoUnavailableReason"
        :content="`${E14_TEXT}：${undoUnavailableReason}`"
        placement="top"
      >
        <span>
          <el-button size="small" disabled>撤销上一步</el-button>
        </span>
      </el-tooltip>
      <el-button
        v-else-if="undoAvailable"
        size="small"
        :disabled="busy"
        @click="$emit('undo')"
      >
        撤销上一步
      </el-button>
      <el-button
        v-if="undoAvailable"
        size="small"
        text
        :disabled="busy"
        @click="$emit('load-undo-candidates')"
      >
        选择其他操作撤销
      </el-button>
    </div>
    <div v-if="undoAvailable && undoList.length" class="undo-list">
      <div class="undo-list-title muted">可撤销操作（最近优先）</div>
      <div v-for="c in undoList" :key="c.snapshot_id" class="undo-row">
        <span class="undo-label">
          {{ c.action_label }}<template v-if="c.channel_labels.length">（{{ c.channel_labels.join('、') }}）</template>
        </span>
        <span class="undo-time muted">{{ formatDateTime(c.created_at) }}</span>
        <el-button size="small" :disabled="busy" @click="$emit('undo-one', c.snapshot_id)">撤销</el-button>
      </div>
    </div>
    <div v-if="!undoAvailable && undoUnavailableReason" class="undo-reason muted">
      {{ E14_TEXT }}（{{ undoUnavailableReason }}）
    </div>
    <!-- 后端无「跳过继续」续接参数：改为引导用户输入新指令（FR-17 失败即停 / 可理解原因） -->
    <div v-if="hasFailure" class="skip-hint muted">
      如需继续处理其余通道，请在下方输入新指令（例如：只处理 1 号通道）
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import AuditedHint from '@/components/common/AuditedHint.vue'
import type { Receipt, ResultSummary, UndoCandidate } from '@/types/api'
import { formatDateTime } from '@/utils/time'
import { RECEIPT_PRESENTATION } from '@/utils/risk'
import { ERROR_PRESENTATION } from '@/utils/error-map'

const props = defineProps<{
  receipts: Receipt[]
  message?: string
  status?: string
  audited?: boolean | null
  undoAvailable?: boolean
  undoUnavailableReason?: string | null
  busy?: boolean
  /** 操作结果摘要（模板即时 / LLM 改写后原位替换） */
  resultSummary?: ResultSummary
  /** 本人仍可撤销的快照列表（点击「选择其他操作撤销」后加载） */
  undoCandidates?: UndoCandidate[]
}>()

defineEmits<{
  (e: 'retry'): void
  (e: 'undo'): void
  (e: 'load-undo-candidates'): void
  (e: 'undo-one', snapshotId: string): void
}>()

const summaryExpanded = ref(false)
const undoList = computed(() => props.undoCandidates ?? [])
const summaryText = computed(() => (props.resultSummary?.text || '').trim())
const isLongSummary = computed(() => summaryText.value.length > 64)

const E14_TEXT = ERROR_PRESENTATION.UNDO_UNAVAILABLE.title
const sortedReceipts = computed(() =>
  [...props.receipts].sort((a, b) => {
    const rank = (r: Receipt) => (r.result === 'failed' || r.result === 'rejected' ? 0 : 1)
    return rank(a) - rank(b) || a.action_index - b.action_index
  }),
)
const successCount = computed(() => props.receipts.filter((r) => r.result === 'success' || r.result === 'undone').length)
const failedCount = computed(() => props.receipts.filter((r) => r.result === 'failed' || r.result === 'rejected').length)
const hasFailure = computed(() => failedCount.value > 0)
const headline = computed(() => {
  if (props.message) return props.message
  if (hasFailure.value) return `已执行 ${successCount.value}/${props.receipts.length}，第 ${(sortedReceipts.value[0]?.action_index ?? 0) + 1} 步失败已停止`
  if (props.status === 'UNDONE') return '已撤销上一步，配置已按操作前快照恢复'
  return `已完成 ${successCount.value}/${props.receipts.length} 项`
})
</script>

<style scoped>
.chat-card {
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
}
.receipt-card.all-success { border-left: 3px solid var(--success); }
.receipt-card.has-failure { border-left: 3px solid var(--danger); }
.summary-block {
  margin-bottom: var(--space-3);
  padding: var(--space-2) var(--space-3);
  border-radius: var(--radius-sm);
  background: var(--primary-soft);
  border-left: 2px solid var(--success);
}
.receipt-card.has-failure .summary-block { border-left-color: var(--danger); }
.summary-text {
  margin: 0 0 var(--space-1);
  font-size: var(--fs-body);
  line-height: 1.6;
  color: var(--text-primary);
  word-break: break-word;
  animation: summary-fade 150ms ease;
}
.summary-text.clamped {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
@keyframes summary-fade { from { opacity: 0; } to { opacity: 1; } }
.summary-meta { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-2); }
.summary-icon { color: var(--primary); font-size: var(--fs-aux); line-height: 1; }
.summary-badge {
  font-size: var(--fs-aux);
  color: var(--text-secondary);
  border: 1px solid var(--border-subtle);
  border-radius: 999px;
  padding: 0 var(--space-2);
  line-height: 1.5;
  white-space: nowrap;
}
.summary-badge.llm { color: var(--primary); border-color: var(--primary); background: var(--bg-elevated); }
.summary-fallback { font-size: var(--fs-aux); color: var(--text-tertiary); }
.summary-pending {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: var(--fs-aux);
  color: var(--text-secondary);
}
.mini-spinner {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  border: 2px solid var(--border-subtle);
  border-top-color: var(--primary);
  animation: summary-spin 0.8s linear infinite;
}
@keyframes summary-spin { to { transform: rotate(360deg); } }
.summary-toggle {
  background: none;
  border: none;
  padding: 0;
  cursor: pointer;
  font-size: var(--fs-aux);
  color: var(--primary);
}
.card-head { display: flex; align-items: center; gap: var(--space-2); margin-bottom: var(--space-2); }
.head-icon { font-weight: 700; color: var(--success); }
.has-failure .head-icon { color: var(--danger); }
.receipt-list { display: flex; flex-direction: column; gap: var(--space-1); }
.receipt-row {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-2);
  border-radius: var(--radius-sm);
  font-size: var(--fs-body);
}
.receipt-row.result-failed,
.receipt-row.result-rejected { background: var(--danger-soft); color: var(--text-primary); }
.receipt-row.result-not_executed { opacity: 0.65; }
.receipt-icon { font-weight: 700; }
.result-failed .receipt-icon, .result-rejected .receipt-icon { color: var(--danger); }
.result-success .receipt-icon { color: var(--success); }
.result-undone .receipt-icon { color: var(--warning); }
.idx { color: var(--text-muted); }
.result-label { font-size: var(--fs-aux); color: var(--text-secondary); }
.reason { color: var(--text-secondary); }
.suggestion { width: 100%; padding-left: 28px; font-size: var(--fs-aux); color: var(--warning); }
.card-actions { display: flex; align-items: center; gap: var(--space-2); margin-top: var(--space-3); }
.undo-reason { margin-top: var(--space-2); }
.undo-list { margin-top: var(--space-2); border-top: 1px dashed var(--border-subtle); padding-top: var(--space-2); }
.undo-list-title { font-size: var(--fs-aux); margin-bottom: var(--space-1); }
.undo-row { display: flex; align-items: center; gap: var(--space-2); padding: 2px 0; font-size: var(--fs-aux); }
.undo-label { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.undo-time { white-space: nowrap; }
.skip-hint { margin-top: var(--space-2); }
</style>
