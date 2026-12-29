<template>
  <span
    class="risk-badge"
    :style="{ color: p.colorVar, backgroundColor: p.softVar, borderColor: p.colorVar }"
    :title="p.hint"
  >
    <span class="risk-icon" aria-hidden="true">{{ p.icon }}</span>
    <span>{{ p.badge }}</span>
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { RiskLevel } from '@/types/api'
import { RISK_PRESENTATION } from '@/utils/risk'

const props = defineProps<{ level: RiskLevel; compact?: boolean }>()
const p = computed(() => RISK_PRESENTATION[props.level])
</script>

<style scoped>
.risk-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border: 1px solid;
  border-radius: var(--radius-pill);
  font-size: var(--fs-aux);
  font-weight: 600;
  line-height: 1.5;
  white-space: nowrap;
}
.risk-icon {
  font-size: 13px;
  font-weight: 700;
}
</style>
