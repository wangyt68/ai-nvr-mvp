<template>
  <div class="chat-card parse-card" :class="`risk-${intent.risk_label}`">
    <div class="card-head">
      <RiskBadge :level="intent.risk_label" />
      <span class="muted">解析结果</span>
    </div>

    <div class="three-part">
      <div><strong>我理解你要做的是：</strong>{{ intent.understood }}</div>
      <div><strong>将执行：</strong>{{ intent.will_execute || `${intent.actions.length} 项动作` }}</div>
      <div><strong>风险：</strong>{{ RISK_PRESENTATION[intent.risk_label].label }}</div>
    </div>

    <div class="actions-header">将执行（共 {{ intent.actions.length }} 条）：</div>
    <div class="actions-list">
      <ActionItemRow
        v-for="(action, idx) in visibleActions"
        :key="idx"
        :action="action"
        :index="idx + 1"
      />
    </div>
    <el-button
      v-if="intent.actions.length > 5"
      link
      type="primary"
      size="small"
      class="expand-btn"
      @click="expanded = !expanded"
    >
      {{ expanded ? '收起其余动作' : `展开其余 ${intent.actions.length - 3} 条` }}
    </el-button>

    <div v-if="intent.impact_summary" class="impact-summary muted">
      影响范围：{{ intent.impact_summary }}
    </div>

    <div class="basis-area">
      <el-button link type="info" size="small" @click="showBasis = !showBasis">
        {{ showBasis ? '收起依据' : '展开依据' }}
      </el-button>
      <div v-if="showBasis" class="basis-content">
        <div><span class="muted">命中规则 / 解析依据：</span>{{ intent.basis || '由后端规则模板解析生成' }}</div>
        <div class="muted mono">
          parser_version: {{ intent.parser_version || '—' }} · prompt_version: {{ intent.prompt_version || '—' }} ·
          confidence: {{ intent.confidence }}
        </div>
      </div>
    </div>

    <!-- 按钮路由（§3.2）：低无确认按钮；中批量需显式确认；高转入卡片 D 无执行按钮 -->
    <div v-if="confirmToken && intent.risk_label === 'medium' && isBatch" class="card-actions">
      <el-button type="primary" size="small" :loading="busy" @click="$emit('confirm', 'confirm')">确认执行</el-button>
      <el-button size="small" :disabled="busy" @click="$emit('confirm', 'cancel')">取消</el-button>
    </div>
    <div v-else-if="intent.risk_label === 'medium' && !isBatch" class="route-hint muted">
      将执行 1 项配置变更，执行后可一键撤销
    </div>
    <div v-else-if="intent.risk_label === 'high'" class="route-hint muted">
      高风险操作需进入二次确认卡片，本卡片不提供执行按钮
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import RiskBadge from '@/components/common/RiskBadge.vue'
import ActionItemRow from '@/components/common/ActionItemRow.vue'
import type { ParsedIntent } from '@/types/api'
import { RISK_PRESENTATION } from '@/utils/risk'

const props = defineProps<{
  intent: ParsedIntent
  confirmToken?: string
  busy?: boolean
}>()

defineEmits<{ (e: 'confirm', action: 'confirm' | 'cancel'): void }>()

const expanded = ref(false)
const showBasis = ref(false)
const visibleActions = computed(() =>
  props.intent.actions.length > 5 && !expanded.value
    ? props.intent.actions.slice(0, 3)
    : props.intent.actions,
)
const isBatch = computed(() =>
  props.intent.actions.some((a) => a.impact_channel_count > 1) ||
  new Set(props.intent.actions.flatMap((a) => a.target_channels || [])).size > 1,
)
</script>

<style scoped>
.chat-card {
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
  box-shadow: var(--shadow-sm);
}
.parse-card.risk-medium { border-top: 2px solid var(--risk-medium); }
.parse-card.risk-high { border-top: 2px solid var(--risk-high); }
.parse-card.risk-low { border-top: 2px solid var(--risk-low); }
.card-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: var(--space-2); }
.three-part { display: flex; flex-direction: column; gap: var(--space-1); font-size: var(--fs-body); }
.three-part strong { color: var(--text-primary); }
.actions-header { margin: var(--space-3) 0 var(--space-2); font-weight: 600; font-size: var(--fs-card-title); }
.actions-list { display: flex; flex-direction: column; }
.expand-btn { padding-left: 0 !important; height: auto !important; }
.impact-summary { margin-top: var(--space-2); }
.basis-area { margin-top: var(--space-2); }
.basis-content {
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  padding: var(--space-2) var(--space-3);
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
  font-size: var(--fs-aux);
}
.card-actions { display: flex; gap: var(--space-2); margin-top: var(--space-3); }
.route-hint { margin-top: var(--space-2); }
</style>
