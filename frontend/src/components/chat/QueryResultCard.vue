<template>
  <div class="chat-card query-card">
    <!-- 查询一句话结论：只读查询结果的口述层（独立于表格明细，矛盾时以表格为准） -->
    <div
      v-if="summaryText"
      class="summary-block"
      :class="{ 'is-pending': querySummary?.status === 'pending' }"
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
          :class="{ llm: querySummary?.mode === 'llm' }"
          :title="querySummary?.notice || ''"
        >
          {{ querySummary?.mode === 'llm' ? 'AI 结论 · 以表格为准' : '自动结论 · 以表格为准' }}
        </span>
        <span v-if="querySummary?.status === 'unavailable'" class="summary-fallback">AI 改写未完成，已保留系统结论</span>
        <span v-if="querySummary?.status === 'pending'" class="summary-pending">
          <span class="mini-spinner" aria-hidden="true" /> 正在整理结论…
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
      <span class="head-icon" aria-hidden="true">✓</span>
      <strong>查询完成</strong>
      <span class="tool-tag">{{ toolLabel }}</span>
      <span v-if="result.rows.length > 1" class="muted count">共 {{ result.rows.length }} 条</span>
      <AuditedHint :audited="result.audited" />
    </div>

    <el-table
      v-if="result.columns.length && result.rows.length"
      :data="result.rows"
      size="small"
      border
      max-height="260"
    >
      <el-table-column
        v-for="col in result.columns"
        :key="col"
        :prop="col"
        :label="columnLabel(col)"
        min-width="96"
        show-overflow-tooltip
      >
        <template #default="{ row }">{{ display(row[col], col) }}</template>
      </el-table-column>
    </el-table>
    <EmptyState v-else title="查询完成，无匹配数据" />

    <div v-if="result.caliber_note" class="caliber muted">口径：{{ result.caliber_note }}</div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import AuditedHint from '@/components/common/AuditedHint.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import type { QueryResult, QuerySummary } from '@/types/api'
import { formatDateTime, formatDurationHours } from '@/utils/time'

const props = defineProps<{
  result: QueryResult
  /** 查询一句话结论（模板即时 / LLM 改写后原位替换） */
  querySummary?: QuerySummary
}>()

const summaryExpanded = ref(false)
const summaryText = computed(() => (props.querySummary?.text || '').trim())
const isLongSummary = computed(() => summaryText.value.length > 64)

/** 工具编码 → 中文名称 */
const TOOL_LABELS: Record<string, string> = {
  'channel.list': '通道列表',
  'device.status': '设备状态',
  'storage.status': '存储状态',
  'event.query': '事件查询',
  'record.query': '录像片段查询',
}

/** 字段键 → 中文表头 */
const COLUMN_LABELS: Record<string, string> = {
  id: '编号',
  channel_id: '通道编号',
  name: '名称',
  group: '分组',
  status: '状态',
  protocol: '协议',
  ip: 'IP 地址',
  recording: '录像中',
  capacity_gb: '总容量(GB)',
  free_gb: '可用空间(GB)',
  usable_record_hours: '可录时长',
  warning: '容量告警',
  ts: '时间',
  type: '事件类型',
  severity: '级别',
  ack_status: '处理状态',
  description: '描述',
  start: '开始时间',
  end: '结束时间',
  size_bytes: '文件大小',
}

/** 枚举值 → 中文文案（与页面展示口径一致） */
const VALUE_LABELS: Record<string, Record<string, string>> = {
  status: { online: '在线', offline: '离线' },
  ack_status: { pending: '待处理', acknowledged: '已确认', ignored: '已忽略' },
  severity: { info: '提示', warning: '警告', critical: '严重' },
  type: {
    motion_detection: '移动侦测',
    video_loss: '视频丢失',
    device_offline: '设备离线',
    disk_error: '磁盘异常',
    illegal_login: '非法登录',
  },
}

const TIME_COLUMNS = new Set(['ts', 'start', 'end', 'created_at', 'updated_at', 'last_heartbeat_at'])

const toolLabel = computed(() => TOOL_LABELS[props.result.tool] || props.result.tool)

function columnLabel(col: string): string {
  return COLUMN_LABELS[col] || col
}

function formatBytes(n: number): string {
  if (!Number.isFinite(n) || n < 0) return '—'
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`
}

function display(value: unknown, col: string): string {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (typeof value === 'string') {
    const mapped = VALUE_LABELS[col]?.[value]
    return mapped || value
  }
  if (typeof value === 'number') {
    if (TIME_COLUMNS.has(col)) return formatDateTime(value)
    if (col === 'size_bytes') return formatBytes(value)
    if (col === 'usable_record_hours') return formatDurationHours(value)
    return Number.isInteger(value) ? String(value) : String(Number(value.toFixed(2)))
  }
  return String(value)
}
</script>

<style scoped>
.chat-card {
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-left: 3px solid var(--success);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
}
.summary-block {
  margin-bottom: var(--space-3);
  padding: var(--space-2) var(--space-3);
  border-radius: var(--radius-sm);
  background: var(--primary-soft);
  border-left: 2px solid var(--primary);
}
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
.card-head { display: flex; align-items: center; gap: var(--space-2); margin-bottom: var(--space-2); flex-wrap: wrap; }
.head-icon { color: var(--success); font-weight: 700; }
.tool-tag {
  font-size: var(--fs-aux);
  color: var(--primary);
  background: var(--primary-soft);
  border-radius: var(--radius-pill);
  padding: 1px 8px;
  line-height: 1.6;
}
.count { font-size: var(--fs-aux); }
.caliber { margin-top: var(--space-2); font-size: var(--fs-aux); }
</style>
