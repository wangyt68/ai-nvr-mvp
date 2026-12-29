import { apiFetch, genIdempotencyKey, unwrap } from './client'
import type { EventRule, EventItem, RecordPlan } from '@/types/business'

export const recordPlansApi = {
  list(): Promise<RecordPlan[] | { items: RecordPlan[] }> {
    return apiFetch('GET', '/api/record-plans').then(unwrap)
  },

  put(channelId: number, plan: Omit<RecordPlan, 'channel_id'>): Promise<RecordPlan & { snapshot_id?: string }> {
    return apiFetch('PUT', `/api/record-plans/${channelId}`, plan, {
      idempotencyKey: genIdempotencyKey('record-plan'),
    }).then(unwrap)
  },
}

export const eventRulesApi = {
  get(channelId: number): Promise<EventRule> {
    return apiFetch('GET', `/api/event-rules/${channelId}`).then(unwrap)
  },

  put(channelId: number, rule: Omit<EventRule, 'channel_id'>): Promise<EventRule & { snapshot_id?: string }> {
    return apiFetch('PUT', `/api/event-rules/${channelId}`, rule, {
      idempotencyKey: genIdempotencyKey('event-rule'),
    }).then(unwrap)
  },
}

export interface EventQuery {
  start?: number
  end?: number
  page?: number
  page_size?: number
  channel_ids?: number[]
  type?: string
  status?: string
  keyword?: string
  sort?: string
}

export interface EventListData {
  events: EventItem[]
  total: number
  page: number
  page_size: number
}

export const eventsApi = {
  list(params: EventQuery = {}): Promise<EventListData> {
    const qs = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (v === undefined || v === '' || (Array.isArray(v) && v.length === 0)) return
      qs.set(k, Array.isArray(v) ? v.join(',') : String(v))
    })
    return apiFetch('GET', `/api/events${qs.toString() ? `?${qs}` : ''}`).then(unwrap)
  },

  ack(eventId: number, status: 'acknowledged' | 'ignored'): Promise<{ event_id: number; ack_status: string }> {
    return apiFetch('PATCH', `/api/events/${eventId}/ack`, { action: status }, {
      idempotencyKey: genIdempotencyKey('event-ack'),
    }).then(unwrap)
  },
}
