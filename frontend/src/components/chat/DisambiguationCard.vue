<template>
  <div class="chat-card clarify-card">
    <div class="card-head">
      <span class="icon-badge" aria-hidden="true">?</span>
      <strong>需要你确认一下操作对象</strong>
    </div>
    <div class="prompt">{{ clarification.prompt }}</div>

    <!-- 通道歧义：候选无默认选中（M7 100%，绝不猜测执行） -->
    <div v-if="clarification.reason === 'AMBIGUOUS_CHANNEL'" class="candidates">
      <div
        v-for="c in clarification.candidates"
        :key="c.channel_id"
        class="candidate"
        :class="{ selected: selectedId === c.channel_id, offline: c.status === 'offline', unauthorized: !c.authorized }"
        @click="select(c)"
      >
        <input
          type="radio"
          :name="`clarify-${cardId}`"
          :checked="selectedId === c.channel_id"
          :disabled="!c.authorized"
          @change="select(c)"
        />
        <div class="candidate-body">
          <span class="alias">{{ c.alias }}</span>
          <span class="mono muted">CH{{ String(c.channel_id).padStart(2, '0') }}</span>
          <StatusPill :status="c.status" />
          <span v-if="c.status === 'offline'" class="offline-hint">离线通道：选择后可能触发 E-05，请检查设备连接</span>
          <span v-if="!c.authorized" class="offline-hint">未授权通道，不可选择</span>
        </div>
      </div>
    </div>

    <!-- 时间歧义/缺失：固定格式示例 + 起止时间控件（E-04） -->
    <div v-else class="time-clarify">
      <div class="muted">请补充具体回放时间，例如：昨天 15:00 到 16:00</div>
      <div class="time-inputs">
        <el-date-picker v-model="startTime" type="datetime" placeholder="起始时间" value-format="x" size="small" />
        <span>至</span>
        <el-date-picker v-model="endTime" type="datetime" placeholder="结束时间" value-format="x" size="small" />
      </div>
    </div>

    <div class="card-actions">
      <el-button type="primary" size="small" :disabled="!canConfirm" :loading="busy" @click="submit">
        确认选择
      </el-button>
      <el-button size="small" :disabled="busy" @click="$emit('cancel')">取消</el-button>
      <span v-if="!canConfirm" class="muted">未选择时不可确认</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import StatusPill from '@/components/common/StatusPill.vue'
import type { Clarification, ClarificationCandidate } from '@/types/api'

const props = defineProps<{
  cardId: string
  clarification: Clarification
  busy?: boolean
}>()

const emit = defineEmits<{
  (e: 'select', value: { channelId?: number; timeRange?: { start: number; end: number } }): void
  (e: 'cancel'): void
}>()

/** 绝不默认选中任一候选（MVP-01B §3.3 / M7） */
const selectedId = ref<number | null>(null)
const startTime = ref<number | null>(null)
const endTime = ref<number | null>(null)

function select(c: ClarificationCandidate): void {
  if (!c.authorized) return
  selectedId.value = c.channel_id
}

const canConfirm = computed(() => {
  if (props.clarification.reason === 'AMBIGUOUS_TIME') {
    return !!startTime.value && !!endTime.value && startTime.value < endTime.value
  }
  return selectedId.value !== null
})

function submit(): void {
  if (props.clarification.reason === 'AMBIGUOUS_TIME') {
    if (!startTime.value || !endTime.value) return
    emit('select', { timeRange: { start: startTime.value, end: endTime.value } })
  } else if (selectedId.value !== null) {
    emit('select', { channelId: selectedId.value })
  }
}
</script>

<style scoped>
.chat-card {
  background: var(--bg-elevated);
  border: 1px solid var(--info);
  border-left: 3px solid var(--info);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
}
.card-head { display: flex; align-items: center; gap: var(--space-2); margin-bottom: var(--space-2); }
.icon-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--info-soft);
  color: var(--info);
  font-weight: 700;
}
.prompt { margin-bottom: var(--space-3); }
.candidates { display: flex; flex-direction: column; gap: var(--space-2); }
.candidate {
  display: flex;
  align-items: flex-start;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-3);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  background: var(--bg-surface);
  cursor: pointer;
}
.candidate:hover:not(.unauthorized) { border-color: var(--info); }
.candidate.selected { border-color: var(--primary); background: var(--primary-soft); }
.candidate.offline { background: var(--neutral-soft); }
.candidate.unauthorized { opacity: 0.55; cursor: not-allowed; }
.candidate-body { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-2); font-size: var(--fs-body); }
.alias { font-weight: 600; }
.offline-hint { font-size: var(--fs-aux); color: var(--text-secondary); width: 100%; }
.time-clarify { display: flex; flex-direction: column; gap: var(--space-2); }
.time-inputs { display: flex; align-items: center; gap: var(--space-2); flex-wrap: wrap; }
.card-actions { display: flex; align-items: center; gap: var(--space-2); margin-top: var(--space-3); }
</style>
