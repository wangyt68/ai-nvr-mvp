<template>
  <div class="login-page">
    <div class="login-card card-surface">
      <div class="login-brand">
        <span class="brand-mark">NVR</span>
        <h1>AI 网络硬盘录像机</h1>
        <p class="muted">本地边缘 · 一句话安全操作设备</p>
      </div>

      <!-- 首次登录强制改密（MVP-02 §5 / S1） -->
      <template v-if="forceChange">
        <el-alert
          type="warning"
          :closable="false"
          show-icon
          title="首次登录需修改初始密码"
          description="密码至少 8 位，包含大小写字母与数字，且不得与最近 3 次相同"
        />
        <el-form label-position="top" @submit.prevent="submitChange">
          <el-form-item label="当前密码" required>
            <el-input v-model="oldPassword" type="password" show-password autocomplete="current-password" />
          </el-form-item>
          <el-form-item label="新密码" required>
            <el-input v-model="newPassword" type="password" show-password autocomplete="new-password" />
          </el-form-item>
          <el-form-item label="确认新密码" required>
            <el-input v-model="confirmPassword" type="password" show-password autocomplete="new-password" />
          </el-form-item>
          <div v-if="errorText" class="login-error">{{ errorText }}</div>
          <el-button type="primary" :loading="submitting" native-type="submit" class="submit-btn">
            确认改密并进入
          </el-button>
        </el-form>
      </template>

      <template v-else>
        <el-form label-position="top" @submit.prevent="submitLogin">
          <el-form-item label="用户名" required>
            <el-input v-model="username" autocomplete="username" placeholder="请输入用户名" />
          </el-form-item>
          <el-form-item label="密码" required>
            <el-input v-model="password" type="password" show-password autocomplete="current-password" placeholder="请输入密码" />
          </el-form-item>
          <div v-if="sessionNotice" class="login-notice">{{ sessionNotice }}</div>
          <div v-if="errorText" class="login-error">{{ errorText }}</div>
          <el-button type="primary" :loading="submitting" native-type="submit" class="submit-btn">
            登录
          </el-button>
        </el-form>
        <div class="footnote muted">连续 5 次密码错误将临时锁定账号 5 分钟；所有登录与操作均记入审计</div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { authApi } from '@/api/auth'
import { ApiError } from '@/api/client'
import { loadDraft } from '@/utils/auth'

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()
const chat = useChatStore()

const username = ref('admin')
const password = ref('')
const oldPassword = ref('')
const newPassword = ref('')
const confirmPassword = ref('')
const submitting = ref(false)
const errorText = ref('')

const forceChange = computed(() => auth.mustChangePassword)
const sessionNotice = computed(() => auth.sessionExpiredNotice)

async function submitLogin(): Promise<void> {
  errorText.value = ''
  if (!username.value.trim() || !password.value) {
    errorText.value = '请输入用户名和密码'
    return
  }
  submitting.value = true
  try {
    const res = await auth.login(username.value.trim(), password.value)
    if (res.code !== 'OK') {
      errorText.value = res.message || '登录失败，请核对账号密码'
      return
    }
    auth.sessionExpiredNotice = ''
    if (auth.mustChangePassword) {
      // 首登强制改密：把刚输入的初始密码带入「当前密码」，减少重复输入
      oldPassword.value = password.value
      password.value = ''
      return
    }
    await afterLogin()
  } catch (err) {
    errorText.value = err instanceof ApiError ? err.message : '登录失败，请检查网络后重试'
  } finally {
    submitting.value = false
  }
}

async function submitChange(): Promise<void> {
  errorText.value = ''
  if (newPassword.value !== confirmPassword.value) {
    errorText.value = '两次输入的新密码不一致'
    return
  }
  submitting.value = true
  try {
    const res = await authApi.changePassword(oldPassword.value, newPassword.value)
    if (res.code !== 'OK') {
      errorText.value = res.message || '修改密码失败'
      return
    }
    if (auth.user) auth.user.must_change_password = false
    await afterLogin()
  } catch (err) {
    errorText.value = err instanceof ApiError ? err.message : '修改密码失败，请重试'
  } finally {
    submitting.value = false
  }
}

async function afterLogin(): Promise<void> {
  await Promise.all([chat.init(), chat.refreshAiStatus()])
  // E-13：重登后回填对话草稿
  const draft = loadDraft()
  if (draft) chat.setDraft(draft)
  const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/preview'
  router.replace(redirect)
}
</script>

<style scoped>
.login-page {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  background: radial-gradient(circle at 50% 20%, #1c222b 0%, #0e1116 70%);
}
.login-card {
  width: 400px;
  max-width: calc(100vw - 32px);
  padding: var(--space-8);
  box-shadow: var(--shadow-lg);
}
.login-brand { text-align: center; margin-bottom: var(--space-6); }
.brand-mark {
  display: inline-block;
  background: var(--primary);
  color: #fff;
  font-family: var(--font-mono);
  font-weight: 700;
  padding: 4px 10px;
  border-radius: var(--radius-sm);
  margin-bottom: var(--space-3);
}
.login-brand h1 { font-size: var(--fs-page-title); margin: 0 0 var(--space-1); }
.login-brand p { margin: 0; }
.submit-btn { width: 100%; margin-top: var(--space-2); }
.login-error { color: var(--danger); font-size: var(--fs-aux); margin-bottom: var(--space-2); }
.login-notice { color: var(--warning); font-size: var(--fs-aux); margin-bottom: var(--space-2); }
.footnote { margin-top: var(--space-4); text-align: center; line-height: 1.5; }
</style>
