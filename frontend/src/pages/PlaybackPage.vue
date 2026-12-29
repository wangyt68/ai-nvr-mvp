<template>
  <div class="playback-page">
    <div class="page-header">
      <h1 class="page-title">回放取证</h1>
      <span class="muted">按通道与时间区间回放，支持暂停 / 倍速 / 逐帧 / 抓图 / 下载 MP4</span>
    </div>

    <div class="query-bar card-surface">
      <el-select v-model="channelId" placeholder="选择通道" size="default" style="width: 220px">
        <el-option v-for="ch in preview.channels" :key="ch.id" :label="`${ch.name} (CH${String(ch.id).padStart(2, '0')})`" :value="ch.id" />
      </el-select>
      <el-date-picker v-model="startMs" type="datetime" placeholder="起始时间" value-format="x" />
      <span>至</span>
      <el-date-picker v-model="endMs" type="datetime" placeholder="结束时间" value-format="x" />
      <el-button type="primary" :loading="loading" @click="openPlayback">加载回放</el-button>
      <span v-if="rangeError" class="range-error">{{ rangeError }}</span>
    </div>

    <div v-if="segments.length === 0 && !loading" class="notice-card is-info">
      当前通道与时间区间暂无录像片段，请调整通道或时间范围
    </div>

    <template v-else>
      <div class="player-box">
        <video ref="videoRef" controls class="playback-video" />
        <div v-if="loading" class="loading-overlay">回放加载中…</div>
      </div>

      <PlaybackToolbar
        :playing="playing"
        :speed="speed"
        :downloading="downloading"
        :current-ms="currentMs"
        :end-ms="endMs || Date.now()"
        @toggle-play="togglePlay"
        @update:speed="setSpeed"
        @step-frame="stepFrame"
        @snapshot="snapshot"
        @download="downloadClip"
      />

      <div class="segments card-surface">
        <div class="section-title">录像片段（共 {{ segments.length }} 段）</div>
        <el-table :data="segments" size="small" border>
          <el-table-column label="开始" :formatter="formatColTime" width="190" />
          <el-table-column label="结束" :formatter="formatColTime" width="190" />
          <el-table-column label="路径" prop="path" show-overflow-tooltip />
        </el-table>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import PlaybackToolbar from '@/components/preview/PlaybackToolbar.vue'
import { playbackApi } from '@/api/playback'
import { usePreviewStore } from '@/stores/preview'
import { formatDateTime } from '@/utils/time'
import { presentationFor } from '@/utils/error-map'
import { ApiError } from '@/api/client'
import type { RecordingSegment } from '@/types/business'

const route = useRoute()
const preview = usePreviewStore()

const channelId = ref<number>(Number(route.query.channel_id) || 0)
const startMs = ref<number>(Date.now() - 24 * 3600 * 1000)
const endMs = ref<number>(Date.now())
const loading = ref(false)
const downloading = ref(false)
const playing = ref(false)
const speed = ref(1)
const currentMs = ref(0)
const segments = ref<RecordingSegment[]>([])
const playbackUrl = ref('')
const videoRef = ref<HTMLVideoElement | null>(null)
const rangeError = ref('')

const range = computed(() => ({ start: startMs.value, end: endMs.value }))

function formatColTime(_r: unknown, _c: unknown, v: unknown): string {
  return formatDateTime(Number(v))
}

onMounted(() => {
  if (!channelId.value && preview.channels.length) channelId.value = preview.channels[0].id
})
watch(() => preview.channels.length, () => {
  if (!channelId.value && preview.channels.length) channelId.value = preview.channels[0].id
})

async function openPlayback(): Promise<void> {
  rangeError.value = ''
  if (!channelId.value) { rangeError.value = '请选择通道'; return }
  if (!startMs.value || !endMs.value || startMs.value >= endMs.value) {
    rangeError.value = presentationFor('INVALID_PARAM').title
    return
  }
  loading.value = true
  try {
    const [rec, urlData] = await Promise.all([
      playbackApi.recordings(channelId.value, range.value),
      playbackApi.url(channelId.value, range.value),
    ])
    segments.value = rec.segments || []
    playbackUrl.value = urlData.playback_url
    if (videoRef.value && playbackUrl.value) {
      videoRef.value.src = playbackUrl.value
      videoRef.value.load()
      playing.value = false
    }
  } catch (err) {
    const code = err instanceof ApiError ? err.code : 'INTERNAL_ERROR'
    ElMessage.error(err instanceof Error ? err.message : presentationFor(code).title)
  } finally {
    loading.value = false
  }
}

function togglePlay(): void {
  const el = videoRef.value
  if (!el) return
  if (el.paused) { void el.play(); playing.value = true }
  else { el.pause(); playing.value = false }
}
function setSpeed(s: number): void {
  speed.value = s
  if (videoRef.value) videoRef.value.playbackRate = s
}
function stepFrame(): void {
  if (!videoRef.value) return
  videoRef.value.pause()
  playing.value = false
  videoRef.value.currentTime += 1 / 25
}
function snapshot(): void {
  const el = videoRef.value
  if (!el) return
  const canvas = document.createElement('canvas')
  canvas.width = el.videoWidth || 640
  canvas.height = el.videoHeight || 360
  canvas.getContext('2d')?.drawImage(el, 0, 0, canvas.width, canvas.height)
  const link = document.createElement('a')
  link.download = `snapshot-CH${channelId.value}-${Date.now()}.png`
  link.href = canvas.toDataURL('image/png')
  link.click()
}
async function downloadClip(): Promise<void> {
  downloading.value = true
  try {
    const data = await playbackApi.clip(channelId.value, range.value)
    if (data.download_url) window.open(data.download_url, '_blank')
    else ElMessage.success('片段下载已开始')
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '片段下载失败，请检查连接后重试')
  } finally {
    downloading.value = false
  }
}
</script>

<style scoped>
.query-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-3);
  padding: var(--space-3) var(--space-4);
  margin-bottom: var(--space-4);
}
.range-error { color: var(--danger); font-size: var(--fs-aux); }
.player-box {
  position: relative;
  background: var(--bg-video);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  overflow: hidden;
  margin-bottom: var(--space-3);
}
.playback-video { width: 100%; max-height: 60vh; display: block; }
.loading-overlay {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(14, 17, 22, 0.7);
  color: var(--text-secondary);
}
.segments { padding: var(--space-4); margin-top: var(--space-4); }
</style>
