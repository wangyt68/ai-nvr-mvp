<template>
  <div class="preview-page">
    <div class="page-header">
      <h1 class="page-title">实时预览</h1>
      <div class="header-tools">
        <LayoutSwitcher v-model="preview.layout" :channel-count="usableCount" @update:model-value="onLayoutChange" />
        <span class="muted">在线 {{ preview.onlineCount }} / 共 {{ preview.channels.length }} 路</span>
        <el-button size="small" @click="preview.loadChannels()">刷新</el-button>
      </div>
    </div>

    <!-- 通道选择条（按权限数据范围来自后端） -->
    <div class="channel-bar card-surface">
      <span class="muted">画面通道：</span>
      <el-checkbox-group v-model="preview.selectedChannelIds" :max="preview.layout" size="small" @change="onSelectionChange">
        <el-checkbox
          v-for="ch in preview.channels"
          :key="ch.id"
          :value="ch.id"
          :disabled="ch.status === 'offline'"
        >
          {{ ch.name }} (CH{{ String(ch.id).padStart(2, '0') }})<span v-if="ch.status === 'offline'" class="muted"> · 离线</span>
        </el-checkbox>
      </el-checkbox-group>
    </div>

    <div v-if="preview.error" class="notice-card is-error">{{ preview.error }}</div>
    <EmptyState v-else-if="!preview.loading && preview.channels.length === 0" title="暂无可预览通道" description="请先在通道管理中添加 IPC 设备" />

    <PreviewGrid
      v-else
      :layout="preview.layout"
      :channels="preview.channels"
      :selected-channel-ids="preview.selectedChannelIds"
      @fullscreen="onFullscreen"
      @playback="onPlayback"
    />

    <!-- 单路全屏弹窗 -->
    <el-dialog v-model="fullscreenVisible" :title="fullscreenTitle" width="80%" top="5vh" destroy-on-close>
      <PreviewGrid
        v-if="fullscreenChannel"
        :layout="1"
        :channels="[fullscreenChannel]"
        :selected-channel-ids="[fullscreenChannel.id]"
      />
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import LayoutSwitcher from '@/components/preview/LayoutSwitcher.vue'
import PreviewGrid from '@/components/preview/PreviewGrid.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { usePreviewStore } from '@/stores/preview'
import type { Channel } from '@/types/business'

const router = useRouter()
const preview = usePreviewStore()
const fullscreenChannel = ref<Channel | null>(null)
const fullscreenVisible = ref(false)

const usableCount = computed(() => preview.channels.filter((c) => c.status === 'online').length)
const fullscreenTitle = computed(() =>
  fullscreenChannel.value ? `${fullscreenChannel.value.name} · CH${String(fullscreenChannel.value.id).padStart(2, '0')} 单路全屏` : '单路全屏',
)

function onLayoutChange(next: 1 | 4 | 9): void {
  preview.setLayout(next)
}
function onSelectionChange(): void {
  preview.setLayout(preview.layout, preview.selectedChannelIds)
}
function onFullscreen(channelId: number): void {
  fullscreenChannel.value = preview.channels.find((c) => c.id === channelId) || null
  fullscreenVisible.value = true
}
function onPlayback(channelId: number): void {
  router.push({ path: '/playback', query: { channel_id: String(channelId) } })
}
</script>

<style scoped>
.header-tools { display: flex; align-items: center; gap: var(--space-4); flex-wrap: wrap; }
.channel-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-3);
  padding: var(--space-2) var(--space-4);
  margin-bottom: var(--space-4);
}
</style>
