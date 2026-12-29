import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { authApi } from '@/api/auth'
import { registerSessionExpiredHandler } from '@/api/client'
import type { AuthUser, Capability, RoleCode } from '@/types/business'
import { clearAccessToken, clearDraft, hasCapability, saveDraft } from '@/utils/auth'

export const useAuthStore = defineStore('auth', () => {
  const user = ref<AuthUser | null>(null)
  const initialized = ref(false)
  const sessionExpiredNotice = ref('')

  const isLoggedIn = computed(() => !!user.value)
  const role = computed<RoleCode | undefined>(() => user.value?.role)
  const capabilities = computed<Capability[]>(() => user.value?.capabilities || [])
  const mustChangePassword = computed(() => !!user.value?.must_change_password)

  function can(cap: Capability): boolean {
    return hasCapability(role.value, capabilities.value, cap)
  }

  function isAdmin(): boolean {
    return role.value === 'admin'
  }

  async function fetchMe(): Promise<boolean> {
    try {
      user.value = await authApi.me()
      return true
    } catch {
      user.value = null
      return false
    } finally {
      initialized.value = true
    }
  }

  async function login(username: string, password: string) {
    const res = await authApi.login(username, password)
    if (res.code !== 'OK') return res
    // 以 /api/auth/me 为准取最新用户信息（含 must_change_password，首登改密前该端点放行）；
    // 只有 me 失败时才回退用登录响应里的 user，且不得用 undefined 覆盖 must_change_password。
    const fetched = await fetchMe()
    if (!fetched && res.data?.user) {
      user.value = {
        ...res.data.user,
        must_change_password:
          res.data.must_change_password ?? res.data.user.must_change_password ?? false,
      }
    }
    return res
  }

  async function logout(): Promise<void> {
    await authApi.logout()
    user.value = null
    sessionExpiredNotice.value = ''
    clearDraft()
  }

  /** 会话超时（E-13）：保留对话草稿并跳转登录 */
  function handleSessionExpired(message: string): void {
    user.value = null
    sessionExpiredNotice.value = message || '登录已超时，请重新登录后继续'
    clearAccessToken()
  }

  /** 保存草稿，供 E-13 重登后回填（草稿由 chat store 维护，此处仅注册钩子） */
  function setDraft(draft: string): void {
    saveDraft(draft)
  }

  registerSessionExpiredHandler(handleSessionExpired)

  return {
    user,
    initialized,
    isLoggedIn,
    role,
    capabilities,
    mustChangePassword,
    sessionExpiredNotice,
    can,
    isAdmin,
    fetchMe,
    login,
    logout,
    handleSessionExpired,
    setDraft,
  }
})
