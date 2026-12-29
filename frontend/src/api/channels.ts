import { apiFetch, genIdempotencyKey, unwrap } from './client'
import type { Channel, ChannelCreatePayload, Paginated } from '@/types/business'

export interface ChannelQuery {
  page?: number
  page_size?: number
  group?: string
  name?: string
  status?: 'online' | 'offline'
}

export const channelsApi = {
  list(params: ChannelQuery = {}): Promise<Channel[] | Paginated<Channel>> {
    const qs = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== '') qs.set(k, String(v))
    })
    const suffix = qs.toString() ? `?${qs}` : ''
    return apiFetch('GET', `/api/channels${suffix}`).then(unwrap)
  },

  get(channelId: number): Promise<Channel> {
    return apiFetch('GET', `/api/channels/${channelId}`).then(unwrap)
  },

  create(payload: ChannelCreatePayload): Promise<Channel> {
    return apiFetch('POST', '/api/channels', payload, {
      idempotencyKey: genIdempotencyKey('channel-create'),
    }).then(unwrap)
  },

  patch(channelId: number, payload: { name?: string; enabled?: boolean; group_name?: string }): Promise<{
    channel_id: number
    snapshot_id?: string
  }> {
    return apiFetch('PATCH', `/api/channels/${channelId}`, payload, {
      idempotencyKey: genIdempotencyKey('channel-patch'),
    }).then(unwrap)
  },
}
