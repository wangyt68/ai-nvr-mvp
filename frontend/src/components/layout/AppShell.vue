<template>
  <div class="app-shell">
    <StatusBar />
    <div class="shell-body">
      <SideNav />
      <main class="content-area">
        <router-view />
      </main>
      <AiAssistantPanel />
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, watch } from 'vue'
import { useRouter } from 'vue-router'
import StatusBar from './StatusBar.vue'
import SideNav from './SideNav.vue'
import AiAssistantPanel from '@/components/chat/AiAssistantPanel.vue'
import { useAuthStore } from '@/stores/auth'
import { usePreviewStore } from '@/stores/preview'
import { useChatStore } from '@/stores/chat'

const router = useRouter()
const auth = useAuthStore()
const preview = usePreviewStore()
const chat = useChatStore()

let syncTimer: number | undefined

onMounted(() => {
  preview.loadChannels()
  preview.loadStatus()
  chat.init()
  // 通道心跳与存储状态周期刷新（录像主链路独立于 AI）
  syncTimer = window.setInterval(() => {
    if (auth.isLoggedIn) {
      preview.loadChannels()
      preview.loadStatus()
    }
  }, 15000)
})
onUnmounted(() => {
  if (syncTimer) window.clearInterval(syncTimer)
})

/** 对话卡片引发的联动（FR-10）：如 AI 切换预览布局后自动跳转并让出可视区 */
watch(
  () => chat.pendingNavigation,
  (nav) => {
    if (!nav) return
    if (nav.page === 'preview' && nav.channelIds?.length) {
      preview.applyAiLayout((nav.layout || 4) as 1 | 4 | 9, nav.channelIds)
    }
    router.push(nav.page === 'preview' ? '/preview' : nav.page === 'playback' ? '/playback' : nav.page)
    chat.consumeNavigation()
  },
)
</script>

<style scoped>
.app-shell {
  width: 100%;
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--bg-canvas);
}
.shell-body {
  flex: 1;
  min-height: 0;
  display: flex;
}
.content-area {
  flex: 1;
  min-width: 0;
  min-height: 0;
  overflow-y: auto;
  padding: var(--space-5) var(--space-6);
  background: var(--bg-canvas);
}
@media (max-width: 1279px) {
  .content-area { padding: var(--space-4); }
}
</style>
