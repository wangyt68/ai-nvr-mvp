<template>
  <div class="layout-switcher">
    <el-radio-group :model-value="modelValue" size="small" @update:model-value="$emit('update:modelValue', $event as 1|4|9)">
      <el-radio-button :value="1" :disabled="!canUse(1)">1 分屏</el-radio-button>
      <el-radio-button :value="4" :disabled="!canUse(4)">4 分屏</el-radio-button>
      <el-radio-button :value="9" :disabled="!canUse(9)">9 分屏</el-radio-button>
    </el-radio-group>
    <span class="muted">可用通道 {{ channelCount }} 路</span>
  </div>
</template>

<script setup lang="ts">
const props = defineProps<{ modelValue: 1 | 4 | 9; channelCount: number }>()
defineEmits<{ (e: 'update:modelValue', value: 1 | 4 | 9): void }>()

function canUse(layout: 1 | 4 | 9): boolean {
  return layout === 1 ? props.channelCount >= 1 : props.channelCount >= Math.min(layout, 4)
}
</script>

<style scoped>
.layout-switcher { display: inline-flex; align-items: center; gap: var(--space-3); }
</style>
