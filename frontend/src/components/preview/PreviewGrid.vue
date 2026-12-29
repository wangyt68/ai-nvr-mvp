<template>
  <div class="preview-grid" :class="`cols-${layout === 1 ? 1 : layout === 4 ? 2 : 3}`">
    <ChannelTile
      v-for="ch in visibleChannels"
      :key="ch.id"
      :channel="ch"
      @fullscreen="$emit('fullscreen', $event)"
      @playback="$emit('playback', $event)"
    />
    <div v-for="n in emptySlots" :key="`empty-${n}`" class="empty-slot muted">
      未选择通道
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import ChannelTile from './ChannelTile.vue'
import type { Channel } from '@/types/business'

const props = defineProps<{
  layout: 1 | 4 | 9
  channels: Channel[]
  selectedChannelIds: number[]
}>()

defineEmits<{ (e: 'fullscreen', channelId: number): void; (e: 'playback', channelId: number): void }>()

const visibleChannels = computed(() => {
  const picked = props.selectedChannelIds
    .map((id) => props.channels.find((c) => c.id === id))
    .filter((c): c is Channel => !!c)
  return picked.length > 0 ? picked.slice(0, props.layout) : props.channels.slice(0, props.layout)
})
const emptySlots = computed(() => Math.max(0, props.layout - visibleChannels.value.length))
</script>

<style scoped>
.preview-grid {
  display: grid;
  gap: var(--space-3);
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
.preview-grid.cols-1 { grid-template-columns: minmax(0, 1fr); }
.preview-grid.cols-3 { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.empty-slot {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 180px;
  aspect-ratio: 16 / 9;
  border: 1px dashed var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--bg-canvas);
}
</style>
