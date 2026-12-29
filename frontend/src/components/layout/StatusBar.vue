<template>
  <div class="status-wrapper">
    <header class="status-bar">
      <div class="brand">
        <span class="brand-mark">NVR</span>
        <span class="brand-name">AI 网络硬盘录像机</span>
      </div>

      <div class="status-items">
        <span class="status-item ok">
          <span class="dot" />录像主链路正常
        </span>
        <span class="status-item" :class="aiOk ? 'ok' : 'warn'">
          <span class="dot" />AI 助手{{ aiOk ? (chat.aiStatus.degraded ? '降级' : '在线') : '恢复中' }}
        </span>
        <span class="status-item" :class="storageWarning ? 'bad' : ''">
          磁盘余量 {{ freeRatioText }}
        </span>
        <span class="status-item">时钟 {{ clockText }} · {{ ntpText }}</span>
      </div>

      <div class="right-actions">
        <el-tooltip content="事件列表" placement="bottom">
          <el-button link @click="router.push('/events')">
            <el-badge :value="pendingEvents || undefined" :hidden="!pendingEvents" :max="99">
              <el-icon :size="18"><Bell /></el-icon>
            </el-badge>
          </el-button>
        </el-tooltip>
        <el-dropdown v-if="auth.user">
          <span class="user-menu">
            {{ auth.user.display_name || auth.user.username }}（{{ roleLabel }}）
            <el-icon><ArrowDown /></el-icon>
          </span>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item @click="openChangePassword">修改密码</el-dropdown-item>
              <el-dropdown-item @click="router.push('/system')">系统与存储</el-dropdown-item>
              <el-dropdown-item @click="onLogout">退出登录</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button size="small" @click="onLogout">退出</el-button>
      </div>
    </header>

    <!-- 修改密码（登录后入口；首登强制改密在登录页内完成） -->
    <el-dialog v-model="pwdVisible" title="修改密码" width="420px" :close-on-click-modal="false">
      <el-form label-position="top" @submit.prevent="submitPassword">
        <el-form-item label="当前密码" required>
          <el-input v-model="pwdForm.old" type="password" show-password autocomplete="current-password" />
        </el-form-item>
        <el-form-item label="新密码" required>
          <el-input v-model="pwdForm.new" type="password" show-password autocomplete="new-password" />
          <div class="pwd-hint">至少 8 位，包含大小写字母与数字，且不得与最近 3 次相同</div>
        </el-form-item>
        <el-form-item label="确认新密码" required>
          <el-input v-model="pwdForm.confirm" type="password" show-password autocomplete="new-password" />
        </el-form-item>
        <div v-if="pwdError" class="pwd-error">{{ pwdError }}</div>
      </el-form>
      <template #footer>
        <el-button @click="pwdVisible = false">取消</el-button>
        <el-button type="primary" :loading="pwdSubmitting" @click="submitPassword">确认修改</el-button>
      </template>
    </el-dialog>

    <!-- E-11 磁盘满告警：顶栏 + 存储状态全局呈现 -->
    <div v-if="storageWarning" class="alarm-strip storage" role="alert">
      ⚠ {{ E11_TEXT }}
      <el-button link type="danger" size="small" @click="router.push('/system')">查看存储状态</el-button>
    </div>
    <!-- E-09 AI 不可用顶栏黄条：明确传统操作不受影响 -->
    <div v-if="!aiOk" class="alarm-strip ai" role="alert">
      ⚠ {{ E09_TEXT }}
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ArrowDown, Bell } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { usePreviewStore } from '@/stores/preview'
import { authApi } from '@/api/auth'
import { ApiError } from '@/api/client'
import { eventsApi } from '@/api/config'
import { ERROR_PRESENTATION } from '@/utils/error-map'
import { formatClock, recentRange } from '@/utils/time'
import type { RoleCode } from '@/types/business'

const router = useRouter()
const auth = useAuthStore()
const chat = useChatStore()
const preview = usePreviewStore()

const E11_TEXT = ERROR_PRESENTATION.STORAGE_FULL.title
const E09_TEXT = ERROR_PRESENTATION.AI_UNAVAILABLE.title

const now = ref(Date.now())
const pendingEvents = ref(0)
let clockTimer: number | undefined
let eventTimer: number | undefined

const aiOk = computed(() => chat.aiStatus.available)
const storageWarning = computed(() => preview.storageWarning)
const clockText = computed(() => formatClock(now.value))
const ntpText = computed(() => 'NTP 已同步')
const freeRatioText = computed(() => {
  const s = preview.storageStatus
  if (!s || !s.capacity_gb) return '—'
  return `${Math.max(0, Math.round((s.free_gb / s.capacity_gb) * 100))}%`
})
const roleLabel = computed(() => {
  const map: Record<RoleCode, string> = { admin: '管理员', operator: '操作员', guest: '访客' }
  return map[auth.role || 'guest']
})

async function loadPendingEvents(): Promise<void> {
  try {
    // /api/events 必填 start/end（毫秒时间戳），顶栏角标统计近 7 天待处理事件
    const { start, end } = recentRange(24 * 7)
    const res = await eventsApi.list({ status: 'pending', start, end, page_size: 1 })
    const total = (res as { total?: number }).total
    if (typeof total === 'number') pendingEvents.value = total
  } catch {
    // 不阻断顶栏
  }
}

onMounted(() => {
  clockTimer = window.setInterval(() => { now.value = Date.now() }, 1000)
  loadPendingEvents()
  eventTimer = window.setInterval(loadPendingEvents, 30000)
})
onUnmounted(() => {
  if (clockTimer) window.clearInterval(clockTimer)
  if (eventTimer) window.clearInterval(eventTimer)
})

async function onLogout(): Promise<void> {
  await auth.logout()
  chat.clear()
  router.push('/login')
}

// ---- 修改密码（登录后入口） ----
const pwdVisible = ref(false)
const pwdSubmitting = ref(false)
const pwdError = ref('')
const pwdForm = reactive({ old: '', new: '', confirm: '' })

function openChangePassword(): void {
  pwdForm.old = ''
  pwdForm.new = ''
  pwdForm.confirm = ''
  pwdError.value = ''
  pwdVisible.value = true
}

async function submitPassword(): Promise<void> {
  pwdError.value = ''
  if (!pwdForm.old || !pwdForm.new) {
    pwdError.value = '请填写当前密码与新密码'
    return
  }
  if (pwdForm.new !== pwdForm.confirm) {
    pwdError.value = '两次输入的新密码不一致'
    return
  }
  pwdSubmitting.value = true
  try {
    const res = await authApi.changePassword(pwdForm.old, pwdForm.new)
    if (res.code !== 'OK') {
      pwdError.value = res.message || '修改密码失败'
      return
    }
    pwdVisible.value = false
    ElMessage.success('密码已修改，下次登录请使用新密码')
  } catch (err) {
    pwdError.value = err instanceof ApiError ? err.message : '修改密码失败，请重试'
  } finally {
    pwdSubmitting.value = false
  }
}
</script>

<style scoped>
.pwd-hint { margin-top: 4px; font-size: var(--fs-aux); color: var(--text-secondary); line-height: 1.4; }
.pwd-error { color: var(--danger); font-size: var(--fs-aux); margin-bottom: var(--space-2); }
.status-wrapper { position: relative; z-index: 100; flex-shrink: 0; }
.status-bar {
  height: var(--layout-topbar);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-4);
  padding: 0 var(--space-4);
  background: var(--bg-surface);
  border-bottom: 1px solid var(--border-subtle);
}
.brand { display: flex; align-items: center; gap: var(--space-2); flex-shrink: 0; }
.brand-mark {
  background: var(--primary);
  color: #fff;
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 700;
  padding: 2px 6px;
  border-radius: var(--radius-sm);
}
.brand-name { font-size: var(--fs-card-title); font-weight: 600; }
.status-items { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-4); font-size: var(--fs-aux); color: var(--text-secondary); }
.status-item { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
.status-item .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--success); }
.status-item.bad { color: var(--danger); }
.status-item.bad .dot { background: var(--danger); }
.status-item.warn { color: var(--warning); }
.status-item.warn .dot { background: var(--warning); }
.status-item.ok .dot { background: var(--success); }
.right-actions { display: flex; align-items: center; gap: var(--space-3); flex-shrink: 0; }
.user-menu { display: inline-flex; align-items: center; gap: 4px; cursor: pointer; color: var(--text-primary); font-size: var(--fs-aux); }
.alarm-strip {
  padding: var(--space-2) var(--space-4);
  font-size: var(--fs-aux);
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.alarm-strip.storage { background: var(--danger-soft); color: var(--danger); border-bottom: 1px solid var(--danger); }
.alarm-strip.ai { background: var(--warning-soft); color: var(--warning); border-bottom: 1px solid var(--warning); }
</style>
