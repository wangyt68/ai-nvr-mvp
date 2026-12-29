import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { channelsApi } from '@/api/channels'
import { previewApi } from '@/api/preview'
import { storageApi, devicesApi } from '@/api/devices'
import type { Channel, DeviceStatusData, StorageStatusData } from '@/types/business'

/** 预览/回放/通道目录共享状态；AI 联动（FR-10）通过 setLayout 直接驱动画面区 */
export const usePreviewStore = defineStore('preview', () => {
  const channels = ref<Channel[]>([])
  const layout = ref<1 | 4 | 9>(4)
  const selectedChannelIds = ref<number[]>([])
  const loading = ref(false)
  const error = ref('')
  const deviceStatus = ref<DeviceStatusData | null>(null)
  const storageStatus = ref<StorageStatusData | null>(null)
  const lastSyncAt = ref<number | null>(null)

  const onlineCount = computed(() => channels.value.filter((c) => c.status === 'online').length)
  const offlineCount = computed(() => channels.value.filter((c) => c.status === 'offline').length)
  const storageWarning = computed(() => !!storageStatus.value?.warning)

  function asList(raw: unknown): Channel[] {
    if (Array.isArray(raw)) return raw as Channel[]
    if (raw && typeof raw === 'object' && Array.isArray((raw as { items?: unknown }).items)) {
      return (raw as { items: Channel[] }).items
    }
    if (raw && typeof raw === 'object' && Array.isArray((raw as { channels?: unknown }).channels)) {
      return (raw as { channels: Channel[] }).channels
    }
    return []
  }

  async function loadChannels(): Promise<void> {
    loading.value = true
    error.value = ''
    try {
      channels.value = asList(await channelsApi.list({ page_size: 100 }))
      if (selectedChannelIds.value.length === 0 && channels.value.length > 0) {
        selectedChannelIds.value = channels.value
          .filter((c) => c.status === 'online')
          .slice(0, layout.value)
          .map((c) => c.id)
      }
      lastSyncAt.value = Date.now()
    } catch (err) {
      error.value = err instanceof Error ? err.message : '通道列表加载失败，请检查网络后重试'
    } finally {
      loading.value = false
    }
  }

  async function loadStatus(): Promise<void> {
    try {
      const [dev, sto] = await Promise.all([devicesApi.status(), storageApi.status()])
      deviceStatus.value = dev
      storageStatus.value = sto
    } catch {
      // 顶栏状态获取失败不阻断传统 GUI
    }
  }

  /** 1/4/9 分屏切换；通道不足时禁用对应布局 */
  async function setLayout(next: 1 | 4 | 9, channelIds?: number[]): Promise<void> {
    if (channelIds && channelIds.length > 0) selectedChannelIds.value = channelIds.slice(0, next)
    else selectedChannelIds.value = selectedChannelIds.value.slice(0, next)
    layout.value = next
    try {
      await previewApi.layout(next, selectedChannelIds.value)
    } catch {
      // 后端联动失败时保留本地布局，给出非阻塞提示
    }
  }

  /** AI 助手联动预览区（FR-10：preview.set_layout） */
  async function applyAiLayout(next: 1 | 4 | 9, channelIds: number[]): Promise<void> {
    await setLayout(next, channelIds)
  }

  return {
    channels,
    layout,
    selectedChannelIds,
    loading,
    error,
    deviceStatus,
    storageStatus,
    lastSyncAt,
    onlineCount,
    offlineCount,
    storageWarning,
    loadChannels,
    loadStatus,
    setLayout,
    applyAiLayout,
  }
})
