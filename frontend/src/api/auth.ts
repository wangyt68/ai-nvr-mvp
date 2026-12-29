import { apiFetch, unwrap } from './client'
import { clearAccessToken, setAccessToken } from '@/utils/auth'
import type { ApiResponse } from '@/types/api'
import type { AuthUser, LoginData } from '@/types/business'

export const authApi = {
  async login(username: string, password: string): Promise<ApiResponse<LoginData>> {
    const res = await apiFetch<LoginData>(
      'POST',
      '/api/auth/login',
      { username, password },
      { skipAuthRefresh: true },
    )
    if (res.code === 'OK' && res.data?.access_token) setAccessToken(res.data.access_token)
    return res
  },

  async logout(): Promise<void> {
    try {
      await apiFetch('POST', '/api/auth/logout', {})
    } finally {
      clearAccessToken()
    }
  },

  async refresh(): Promise<ApiResponse<{ access_token: string }>> {
    return apiFetch<{ access_token: string }>(
      'POST',
      '/api/auth/refresh',
      {},
      { skipAuthRefresh: true },
    )
  },

  async me(): Promise<AuthUser> {
    // 后端 /api/auth/me 返回 { user, role, capabilities, is_admin, authorized_channels, auth_session_id }；
    // 这里统一解包为 AuthUser（含 must_change_password / display_name 等字段），避免调用方拿到包装对象。
    const data = unwrap(
      await apiFetch<AuthUser | { user?: AuthUser }>('GET', '/api/auth/me'),
    )
    if (data && typeof data === 'object' && 'user' in data && data.user) return data.user
    return data as AuthUser
  },

  async changePassword(oldPassword: string, newPassword: string): Promise<ApiResponse<unknown>> {
    return apiFetch('POST', '/api/auth/change-password', {
      old_password: oldPassword,
      new_password: newPassword,
    })
  },
}
