<template>
  <div class="notice-card" :class="`is-${presentation.tone}`">
    <div class="notice-head">
      <span class="notice-icon" aria-hidden="true">{{ icon }}</span>
      <strong>{{ title }}</strong>
      <span v-if="presentation.eRef !== '-'" class="mono e-ref">{{ presentation.eRef }}</span>
      <AuditedHint :audited="audited" />
    </div>
    <div v-if="presentation.recovery" class="recovery muted">{{ presentation.recovery }}</div>

    <div class="notice-actions" v-if="presentation.action && presentation.action !== 'none'">
      <el-button v-if="presentation.action === 'example'" size="small" link type="primary" @click="$emit('action', 'example')">
        查看可执行示例
      </el-button>
      <el-button v-if="presentation.action === 'channels'" size="small" link type="primary" @click="$emit('action', 'channels')">
        查看通道列表
      </el-button>
      <el-button v-if="presentation.action === 'retry'" size="small" link type="primary" @click="$emit('action', 'retry')">
        重试
      </el-button>
      <el-button v-if="presentation.action === 'storage'" size="small" link type="primary" @click="$emit('action', 'storage')">
        查看存储状态
      </el-button>
      <el-button v-if="presentation.action === 'login'" size="small" link type="primary" @click="$emit('action', 'login')">
        重新登录
      </el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import AuditedHint from '@/components/common/AuditedHint.vue'
import { presentationFor, type NoticeTone } from '@/utils/error-map'

const props = defineProps<{
  code: string
  message?: string
  audited?: boolean | null
}>()

defineEmits<{ (e: 'action', action: string): void }>()

const presentation = computed(() => presentationFor(props.code, props.message))
const title = computed(() => props.message || presentation.value.title)
const ICONS: Record<NoticeTone, string> = {
  error: '✗',
  warning: '⚠',
  info: 'i',
  success: '✓',
}
const icon = computed(() => ICONS[presentation.value.tone])
</script>

<style scoped>
.notice-head {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--space-2);
}
.notice-icon { font-weight: 700; }
.is-error .notice-icon { color: var(--danger); }
.is-warning .notice-icon { color: var(--warning); }
.is-info .notice-icon { color: var(--info); }
.is-success .notice-icon { color: var(--success); }
.e-ref { color: var(--text-muted); font-size: var(--fs-aux); }
.recovery { margin-top: var(--space-1); }
.notice-actions { margin-top: var(--space-2); }
</style>
