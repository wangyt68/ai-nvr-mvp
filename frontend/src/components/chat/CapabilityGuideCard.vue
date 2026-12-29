<template>
  <div class="guide-card">
    <div class="guide-icon" aria-hidden="true">✦</div>
    <div class="guide-title">我可以用一句话帮你查询状态、切换预览/回放、改名或配置录像策略。试试下面的指令：</div>
    <div class="chips">
      <el-button
        v-for="cmd in filteredCommands"
        :key="cmd"
        size="small"
        plain
        @click="$emit('pick', cmd)"
      >
        {{ cmd }}
      </el-button>
    </div>
    <div class="guide-categories muted">
      可用能力：{{ categoryLabels.join(' / ') }}
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { CapabilityGuide } from '@/types/api'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{ guide: CapabilityGuide }>()
defineEmits<{ (e: 'pick', command: string): void }>()

const auth = useAuthStore()

const CATEGORY_LABEL: Record<string, string> = {
  query_status: '查询状态',
  preview_playback: '预览回放',
  config_rename_policy: '改名与录像策略',
  config_alarm_rule: '布防规则',
}

/** 权限展示层收敛：访客不显示配置类示例 chips（MVP-01B §3.7 / §1.5） */
const allowed = computed(() => new Set(props.guide.allowed_categories?.length
  ? props.guide.allowed_categories
  : Object.keys(CATEGORY_LABEL)))
const canConfig = computed(() => auth.can('config'))

const filteredCommands = computed(() => {
  const cmds = props.guide.example_commands || []
  if (canConfig.value) return cmds
  // 访客：仅保留查询/预览回放类示例（关键词收敛，后端仍为最终裁决）
  return cmds.filter((c) => !/改名|录像策略|布防|格式化|关闭全部/.test(c))
})
const categoryLabels = computed(() =>
  [...allowed.value]
    .filter((k) => canConfig.value || (k !== 'config_rename_policy' && k !== 'config_alarm_rule'))
    .map((k) => CATEGORY_LABEL[k] || k),
)
</script>

<style scoped>
.guide-card {
  background: var(--bg-elevated);
  border: 1px dashed var(--border-strong);
  border-radius: var(--radius-md);
  padding: var(--space-4);
}
.guide-icon { color: var(--primary); font-size: 20px; margin-bottom: var(--space-2); }
.guide-title { margin-bottom: var(--space-3); line-height: 1.5; }
.chips { display: flex; flex-wrap: wrap; gap: var(--space-2); }
.chips :deep(.el-button) {
  background: var(--primary-soft);
  border-color: var(--border-strong);
  color: var(--text-primary);
  text-align: left;
}
.chips :deep(.el-button:hover) { border-color: var(--primary); color: var(--primary); }
.guide-categories { margin-top: var(--space-3); }
</style>
