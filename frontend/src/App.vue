<template>
  <router-view />
</template>

<script setup lang="ts">
import { onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'

const auth = useAuthStore()
const chat = useChatStore()

onMounted(() => {
  // 会话超时（E-13）轻提示；对话草稿已由 auth/chat store 保留
  if (auth.sessionExpiredNotice) {
    ElMessage.warning(auth.sessionExpiredNotice)
  }
  if (auth.isLoggedIn) chat.init()
})
</script>
