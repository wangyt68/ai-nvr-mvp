<template>
  <div class="empty-state">
    <el-icon :size="32" color="var(--text-muted)"><component :is="icon" /></el-icon>
    <div class="title">{{ title }}</div>
    <div v-if="description" class="desc muted">{{ description }}</div>
    <slot />
  </div>
</template>

<script setup lang="ts">
withDefaults(defineProps<{
  title: string
  description?: string
  icon?: string
}>(), { icon: 'Box' })
</script>

<style scoped>
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--space-2);
  padding: var(--space-8) var(--space-4);
  text-align: center;
  color: var(--text-secondary);
}
.title { font-size: var(--fs-card-title); color: var(--text-primary); font-weight: 600; }
.desc { max-width: 360px; }
</style>
