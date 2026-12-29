<template>
  <div class="channel-tile" :class="`state-${tileState}`">
    <div class="tile-head">
      <span class="name">{{ channel.name }}</span>
      <span class="mono muted">CH{{ String(channel.id).padStart(2, '0') }}</span>
      <StatusPill :status="channel.status" />
      <div class="tile-actions">
        <el-tooltip content="单路全屏" placement="top">
          <el-button link size="small" @click="$emit('fullscreen', channel.id)">
            <el-icon><FullScreen /></el-icon>
          </el-button>
        </el-tooltip>
        <el-tooltip content="跳转回放" placement="top">
          <el-button link size="small" @click="$emit('playback', channel.id)">
            <el-icon><VideoPlay /></el-icon>
          </el-button>
        </el-tooltip>
      </div>
    </div>

    <div class="video-wrap">
      <video ref="videoRef" autoplay muted playsinline />
      <div v-if="tileState !== 'playing'" class="overlay">
        <div v-if="tileState === 'loading'" class="spinner">首帧加载中…</div>
        <div v-else-if="tileState === 'offline'">
          <div class="big-icon" aria-hidden="true">⊘</div>
          <div>通道离线，请检查设备连接</div>
          <el-button size="small" @click="reconnect">重试</el-button>
        </div>
        <div v-else-if="tileState === 'reconnecting'">
          <div class="spinner">断线重连中…</div>
        </div>
        <div v-else>
          <div class="big-icon" aria-hidden="true">▣</div>
          <div>无信号 / 浏览器不支持 HTTP-FLV</div>
        </div>
      </div>
      <el-tooltip v-if="channel.name" :content="channel.name" placement="top">
        <span class="channel-info-trigger" />
      </el-tooltip>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import flvjs, { type FlvPlayer } from 'flv.js'
import { FullScreen, VideoPlay } from '@element-plus/icons-vue'
import StatusPill from '@/components/common/StatusPill.vue'
import { previewApi } from '@/api/preview'
import type { Channel } from '@/types/business'

const props = defineProps<{ channel: Channel }>()
defineEmits<{ (e: 'fullscreen', channelId: number): void; (e: 'playback', channelId: number): void }>()

const videoRef = ref<HTMLVideoElement | null>(null)
const player = ref<FlvPlayer | null>(null)
const tileState = ref<'loading' | 'playing' | 'offline' | 'reconnecting' | 'no_signal'>('loading')
let retryTimer: number | undefined
let retryCount = 0
let destroyed = false

const canPlay = computed(() => props.channel.status === 'online' && props.channel.enabled)

function destroyPlayer(): void {
  if (player.value) {
    try {
      player.value.pause()
      player.value.unload()
      player.value.destroy()
    } catch {
      // ignore
    }
    player.value = null
  }
}

async function connect(): Promise<void> {
  destroyPlayer()
  if (!canPlay.value) {
    tileState.value = 'offline'
    return
  }
  if (!flvjs.isSupported()) {
    tileState.value = 'no_signal'
    return
  }
  tileState.value = 'loading'
  try {
    const data = await previewApi.url(props.channel.id)
    const url = data.flv_url || data.stream_url
    if (!url || destroyed) return
    const p = flvjs.createPlayer({
      type: 'flv',
      url,
      isLive: true,
      enableWorker: true,
      lowLatencyMode: true,
    })
    player.value = p
    if (videoRef.value) p.attachMediaElement(videoRef.value)
    p.on('error', handleStreamError)
    p.load()
    await p.play()
    tileState.value = 'playing'
    retryCount = 0
  } catch {
    handleStreamError()
  }
}

function handleStreamError(): void {
  if (destroyed || !canPlay.value) {
    tileState.value = 'offline'
    return
  }
  // 断线自动重连并提示（FR-02），不影响其他通道
  tileState.value = 'reconnecting'
  retryCount += 1
  if (retryTimer) window.clearTimeout(retryTimer)
  retryTimer = window.setTimeout(connect, Math.min(1000 * retryCount, 5000))
}

function reconnect(): void {
  retryCount = 0
  connect()
}

onMounted(connect)
watch(() => [props.channel.id, props.channel.status, props.channel.enabled], connect)
onBeforeUnmount(() => {
  destroyed = true
  if (retryTimer) window.clearTimeout(retryTimer)
  destroyPlayer()
})
</script>

<style scoped>
.channel-tile {
  display: flex;
  flex-direction: column;
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  overflow: hidden;
}
.channel-tile.state-offline { border-color: var(--neutral); }
.tile-head {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-3);
  background: var(--bg-surface);
  border-bottom: 1px solid var(--border-subtle);
}
.name { font-weight: 600; font-size: var(--fs-card-title); }
.tile-actions { margin-left: auto; display: flex; gap: var(--space-1); }
.video-wrap {
  position: relative;
  flex: 1;
  min-height: 180px;
  background: var(--bg-video);
  aspect-ratio: 16 / 9;
}
.video-wrap video { width: 100%; height: 100%; object-fit: contain; display: block; }
.overlay {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--space-2);
  color: var(--text-secondary);
  background: rgba(14, 17, 22, 0.82);
  font-size: var(--fs-aux);
}
.big-icon { font-size: 28px; color: var(--text-muted); }
.spinner { animation: pulse 1.2s infinite ease-in-out; }
@keyframes pulse { 0%, 100% { opacity: 0.45; } 50% { opacity: 1; } }
.channel-info-trigger { position: absolute; right: 6px; bottom: 6px; width: 8px; height: 8px; }
</style>
