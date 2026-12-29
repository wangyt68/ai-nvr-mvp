<template>
  <div class="playback-toolbar card-surface">
    <el-button :type="playing ? 'primary' : 'default'" size="small" @click="$emit('toggle-play')">
      <el-icon><component :is="playing ? 'VideoPause' : 'VideoPlay'" /></el-icon>
      {{ playing ? '暂停' : '播放' }}
    </el-button>

    <div class="speed-group">
      <span class="muted">倍速</span>
      <el-select :model-value="speed" size="small" style="width: 86px" @update:model-value="$emit('update:speed', $event as number)">
        <el-option v-for="s in SPEEDS" :key="s" :label="`${s}×`" :value="s" />
      </el-select>
    </div>

    <el-button size="small" @click="$emit('step-frame')">逐帧</el-button>
    <el-button size="small" @click="$emit('snapshot')">单帧抓图</el-button>
    <el-button size="small" :loading="downloading" @click="$emit('download')">下载 MP4</el-button>

    <div class="time-display mono muted">
      {{ formatTimeShort(currentMs) }} / {{ formatTimeShort(endMs) }}
    </div>
  </div>
</template>

<script setup lang="ts">
import { formatTimeShort } from '@/utils/time'

defineProps<{
  playing: boolean
  speed: number
  downloading?: boolean
  currentMs: number
  endMs: number
}>()

defineEmits<{
  (e: 'toggle-play'): void
  (e: 'update:speed', value: number): void
  (e: 'step-frame'): void
  (e: 'snapshot'): void
  (e: 'download'): void
}>()

const SPEEDS = [0.25, 0.5, 1, 1.5, 2, 4]
</script>

<style scoped>
.playback-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-3);
  padding: var(--space-3) var(--space-4);
}
.speed-group { display: inline-flex; align-items: center; gap: var(--space-2); }
.time-display { margin-left: auto; }
</style>
