import { apiFetch, unwrap } from './client'
import type { AuditLogItem, DashboardMetrics, Paginated } from '@/types/business'

export interface AuditQuery {
  start?: number
  end?: number
  page?: number
  page_size?: number
  actor_type?: 'ai' | 'human' | ''
  actor?: string
  risk_level?: string
  result?: string
  action?: string
  channel_id?: number
}

export interface AuditExportPayload {
  confirm_text: string
  reason?: string
  actor_type?: string
  risk_level?: string
  result?: string
  action?: string
}

export interface AuditExportResult {
  filename: string
  csv: string
  sha256: string
  rows: number
  truncated: boolean
  anchor_id: string
  exported_at: number
  exported_by: string
}

export interface AuditAnchorRecord {
  anchor_id: string
  created_at: number
  audit_count: number
  last_id: number
  last_hash: string
  anchor_hash: string
  external?: { configured: boolean; ok: boolean; detail: string }
}

export interface AuditAnchorsResult {
  valid: boolean
  chain_valid: boolean
  audit_total: number
  anchor_count: number
  latest: { anchor_id: string; created_at: number; audit_count: number; last_id: number; ok: boolean } | null
  items: AuditAnchorRecord[]
  external_configured: boolean
}

/** /api/metrics/dashboard 原始响应（后端嵌套契约，见 metrics/service.py dashboard） */
export interface DashboardResponse {
  m1?: { rate?: number; numerator?: number; denominator?: number; target?: string; caliber_note?: string }
  m2?: { high_risk_unauthorized_executions?: number; target?: number; caliber_note?: string }
  undo_count?: number
  audit?: { total?: number; ai_total?: number; chain_valid?: boolean; chain_verified_count?: number }
  by_tool?: Record<string, Record<string, number>>
  note?: string
}

export const auditApi = {
  list(params: AuditQuery = {}): Promise<Paginated<AuditLogItem>> {
    const qs = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (v === undefined || v === '') return
      qs.set(k, String(v))
    })
    return apiFetch('GET', `/api/audit-logs${qs.toString() ? `?${qs}` : ''}`).then(unwrap)
  },

  /** 后端嵌套契约 → 前端扁平 VM（DashboardMetrics），模板无需感知后端结构 */
  dashboard(): Promise<DashboardMetrics> {
    return apiFetch('GET', '/api/metrics/dashboard')
      .then((res) => unwrap<DashboardResponse>(res))
      .then((d) => ({
        m1_success_rate: d?.m1?.rate,
        m2_high_risk_blocked: d?.m2?.high_risk_unauthorized_executions,
        undo_count: d?.undo_count,
      }))
  },

  /** 导出审计 CSV：需输入「导出」确认；服务端加水印并记录 audit.export */
  exportCsv(payload: AuditExportPayload): Promise<AuditExportResult> {
    return apiFetch('POST', '/api/audit/export', payload).then(unwrap)
  },

  /** 锚定当前审计链尾（仅管理员） */
  anchor(note = ''): Promise<AuditAnchorRecord> {
    return apiFetch('POST', '/api/audit/anchor', { note }).then(unwrap)
  },

  /** 锚点列表与校验结果（仅管理员） */
  anchors(): Promise<AuditAnchorsResult> {
    return apiFetch('GET', '/api/audit/anchors').then(unwrap)
  },
}
