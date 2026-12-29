import { apiFetch, genIdempotencyKey, unwrap } from './client'
import type { AiServiceStatus } from '@/types/api'
import type { SystemHealth, SystemUser } from '@/types/business'
import type { ApiResponse } from '@/types/api'

export const systemApi = {
  health(): Promise<SystemHealth> {
    return apiFetch('GET', '/api/system/health', undefined, { skipAuthRefresh: true }).then(unwrap)
  },

  users(): Promise<SystemUser[]> {
    return apiFetch('GET', '/api/users').then(unwrap)
  },

  createUser(payload: {
    username: string
    display_name?: string
    role: 'admin' | 'operator' | 'guest'
    password: string
  }): Promise<SystemUser> {
    return apiFetch('POST', '/api/users', payload, {
      idempotencyKey: genIdempotencyKey('user-create'),
    }).then(unwrap)
  },

  channelGrants(
    userId: number,
    grants: { channel_id: number; can_preview: boolean; can_playback: boolean; can_config: boolean; can_export: boolean }[],
  ): Promise<unknown> {
    return apiFetch('PUT', `/api/users/${userId}/channel-grants`, { grants }, {
      idempotencyKey: genIdempotencyKey('channel-grants'),
    }).then(unwrap)
  },

  aiStatus(): Promise<ApiResponse<AiServiceStatus>> {
    return apiFetch<AiServiceStatus>('GET', '/api/agent/status')
  },
}
