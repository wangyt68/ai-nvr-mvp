<template>
  <!-- 非管理员绝不展示卡片 D（MVP-02 §8.6 / E-06/E-07 / M2 一票否决） -->
  <div v-if="card.is_admin" class="chat-card high-card">
    <div class="card-head">
      <RiskBadge level="high" />
      <span class="muted">高风险二次确认</span>
    </div>

    <div class="danger-title">
      ⚠ 高风险操作：{{ card.dry_run?.operation || operationName }}。此操作不可逆，删除后无法自动恢复
    </div>

    <div v-if="card.dry_run" class="dryrun-block">
      <div class="dryrun-head">影响预览（dry-run，来自后端，前端不自行估算）</div>
      <div class="dryrun-grid">
        <div><span class="muted">受影响通道：</span><span class="mono">{{ channelList }}</span></div>
        <div><span class="muted">时间范围：</span>{{ timeRangeText }}</div>
        <div><span class="muted">数据量：</span>{{ card.dry_run.data_volume || '—' }}</div>
      </div>
      <el-button
        v-if="card.dry_run.detail_list?.length"
        link
        type="danger"
        size="small"
        @click="showDetails = !showDetails"
      >
        {{ showDetails ? '收起完整清单' : '展开完整清单' }}
      </el-button>
      <el-table
        v-if="showDetails && card.dry_run.detail_list?.length"
        :data="card.dry_run.detail_list"
        size="small"
        border
        class="detail-table"
      >
        <el-table-column
          v-for="col in detailColumns"
          :key="col"
          :prop="col"
          :label="col"
          show-overflow-tooltip
        />
      </el-table>
    </div>
    <div v-else class="dryrun-loading muted">影响预览尚未返回，暂不可执行</div>

    <div class="confirm-input-area">
      <div class="confirm-hint">需管理员二次确认：请输入「{{ requiredText }}」；取消则不做任何更改</div>
      <el-input
        v-model="typedText"
        size="small"
        class="confirm-input"
        :placeholder="`输入 ${requiredText}`"
        @keyup.enter="tryConfirm"
      />
    </div>

    <div class="card-actions">
      <el-button size="small" :disabled="busy" @click="cancel">取消</el-button>
      <el-button
        type="danger"
        size="small"
        :disabled="!canConfirm"
        :loading="busy"
        @click="tryConfirm"
      >
        确认执行
      </el-button>
      <span v-if="!canConfirm" class="muted">须管理员 + 文字匹配 + dry-run 影响预览三者满足</span>
      <AuditedHint :audited="card.audited" />
    </div>
    <div class="no-bypass muted">无「免确认」「记住授权」入口；取消零副作用</div>
  </div>

  <!-- 非管理员：不展示卡片 D，直接按 E-06/E-07 拒绝并呈现审计标记 -->
  <AlertNoticeCard
    v-else
    code="FORBIDDEN"
    :message="FORBIDDEN_TEXT"
    :audited="true"
  />
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import RiskBadge from '@/components/common/RiskBadge.vue'
import AuditedHint from '@/components/common/AuditedHint.vue'
import AlertNoticeCard from './AlertNoticeCard.vue'
import type { ConfirmCard } from '@/types/api'
import { formatDateTime } from '@/utils/time'
import { ERROR_PRESENTATION } from '@/utils/error-map'

const props = defineProps<{ card: ConfirmCard; confirmToken?: string; busy?: boolean }>()
const emit = defineEmits<{
  (e: 'confirm', confirmText: string, token?: string): void
  (e: 'cancel'): void
}>()

/** 高危凭据：优先卡片级 confirmToken，回退顶层 data.dry_run_token（dry-run 影响清单顶层展开） */
const resolvedToken = computed(() => props.confirmToken || props.card.dry_run?.dry_run_token || undefined)

const FORBIDDEN_TEXT = ERROR_PRESENTATION.FORBIDDEN.title
const requiredText = computed(() => props.card.confirm_text_required || '确认执行')
const typedText = ref('')
const showDetails = ref(false)
const operationName = computed(() => props.card.actions[0]?.tool || '高危操作')
const channelList = computed(() => {
  const ch = props.card.dry_run?.affected_channels || []
  return ch.length ? ch.map((id) => `CH${String(id).padStart(2, '0')}`).join('、') : '—'
})
const timeRangeText = computed(() => {
  const tr = props.card.dry_run?.time_range
  if (!tr?.start || !tr?.end) return '—'
  return `${formatDateTime(tr.start)} ~ ${formatDateTime(tr.end)}`
})
const detailColumns = computed(() => {
  const first = props.card.dry_run?.detail_list?.[0]
  return first ? Object.keys(first) : []
})
const canConfirm = computed(() =>
  props.card.is_admin &&
  !!props.card.dry_run &&
  typedText.value === requiredText.value &&
  !props.busy,
)

function tryConfirm(): void {
  if (canConfirm.value) emit('confirm', typedText.value, resolvedToken.value)
}
function cancel(): void {
  typedText.value = ''
  emit('cancel')
}
</script>

<style scoped>
.chat-card {
  background: var(--bg-elevated);
  border: 1px solid var(--risk-high);
  border-radius: var(--radius-lg);
  padding: var(--space-4);
}
.card-head { display: flex; align-items: center; gap: var(--space-2); margin-bottom: var(--space-2); }
.danger-title { color: var(--danger); font-weight: 600; margin-bottom: var(--space-3); }
.dryrun-block {
  background: var(--danger-soft);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  padding: var(--space-3);
  margin-bottom: var(--space-3);
}
.dryrun-head { font-weight: 600; margin-bottom: var(--space-2); }
.dryrun-grid { display: flex; flex-direction: column; gap: var(--space-1); font-size: var(--fs-body); }
.detail-table { margin-top: var(--space-2); }
.dryrun-loading { margin-bottom: var(--space-3); }
.confirm-input-area { margin-bottom: var(--space-3); }
.confirm-hint { margin-bottom: var(--space-2); font-size: var(--fs-body); }
.confirm-input { max-width: 240px; }
.card-actions { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-2); }
.no-bypass { margin-top: var(--space-2); }
</style>
