/** 传统 REST API 业务实体（对齐 MVP-02 §8.3 / §8.5 与 project/sql/database.sql） */

export type RoleCode = 'admin' | 'operator' | 'guest'
export type Capability = 'preview' | 'playback' | 'config' | 'export' | 'admin'
export type ChannelStatus = 'online' | 'offline'

export interface AuthUser {
  id: number
  username: string
  display_name: string
  role: RoleCode
  role_name?: string
  capabilities: Capability[]
  channel_grants?: ChannelGrant[]
  must_change_password?: boolean
}

export interface ChannelGrant {
  channel_id: number
  can_preview: boolean
  can_playback: boolean
  can_config: boolean
  can_export: boolean
}

export interface LoginData {
  access_token: string
  user: AuthUser
  must_change_password?: boolean
}

export interface Channel {
  id: number
  name: string
  group_name: string
  protocol: 'ONVIF' | 'RTSP'
  ip: string
  port: number
  enabled: boolean
  status: ChannelStatus
  last_heartbeat_at?: number | null
  record_policy?: string
}

export interface ChannelCreatePayload {
  name: string
  protocol: 'ONVIF' | 'RTSP'
  ip: string
  port: number
  username: string
  password: string
  stream_url?: string
  group_name?: string
}

export interface DeviceStatusData {
  total: number
  online: number
  offline: number
  channels?: { channel_id: number; name: string; status: ChannelStatus }[]
}

export interface StorageStatusData {
  capacity_gb: number
  free_gb: number
  usable_record_hours: number
  warning: boolean
  caliber_note?: string
}

export interface StreamUrlData {
  channel_id: number
  flv_url?: string
  playback_url?: string
  stream_url?: string
  expires_at: number
}

export interface StreamUrlsData {
  layout: 1 | 4 | 9
  channel_ids: number[]
  stream_urls: Record<string, string> | StreamUrlData[]
}

export interface PlaybackUrlData {
  channel_id: number
  playback_url: string
  expires_at: number
}

export interface RecordingSegment {
  start: number
  end: number
  path?: string
}

export interface EventItem {
  id: number
  channel_id: number
  channel_name?: string
  ts: number
  type: 'motion_detection' | 'video_loss' | 'device_offline' | 'disk_error' | 'illegal_login'
  severity: 'info' | 'warning' | 'critical'
  ack_status: 'pending' | 'acknowledged' | 'ignored'
  description: string
  acked_by?: number | null
  acked_at?: number | null
}

export interface RecordPlan {
  id?: number
  channel_id: number
  policy_type: 'continuous' | 'scheduled' | 'motion' | 'hybrid' | 'off'
  weekdays: number[]
  time_ranges: { start: string; end: string }[]
  trigger_type?: 'none' | 'motion' | 'event' | 'both'
  retention_days: number
  status?: 'active' | 'disabled' | 'conflict'
}

export interface EventRule {
  id?: number
  channel_id: number
  enabled: boolean
  weekdays: number[]
  time_ranges: { start: string; end: string }[]
  status?: 'active' | 'disabled'
}

export interface AuditLogItem {
  id: number
  actor: number
  actor_name?: string
  actor_type: 'human' | 'ai'
  ts: number
  action: string
  target: string
  params: Record<string, unknown> | string
  risk_level: 'low' | 'medium' | 'high'
  result: 'success' | 'failed' | 'rejected' | 'blocked' | 'cancelled' | 'undone'
  confirm_status: string
  parser_version?: string | null
  prompt_version?: string | null
  request_id: string
  ai_session_id?: string | null
  hash?: string
}

export interface DashboardMetrics {
  m1_success_rate?: number
  m2_high_risk_blocked?: number
  undo_count?: number
  [key: string]: unknown
}

export interface SystemHealth {
  status?: string
  recorder_alive?: boolean
  ai_alive?: boolean
  ntp_synced?: boolean
  version?: string
  [key: string]: unknown
}

export interface SystemUser {
  id: number
  username: string
  display_name: string
  role: RoleCode
  status: 'active' | 'locked' | 'disabled'
  must_change_password?: boolean
  last_login_at?: number | null
}

export interface TimeRangeMs {
  start: number
  end: number
}

export interface Paginated<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}
