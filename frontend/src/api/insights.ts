import { apiFetch, unwrap } from './client'

/** 运营洞察 / 事件卡 / 只读调查 / 技能包接口（2026-12-27 新增） */

export interface InsightSummary {
  text: string
  template_text?: string
  mode: 'template' | 'llm' | string
  status: 'final' | 'unavailable' | string
  notice?: string
  grounded?: boolean
  provider?: string
  model?: string
  latency_ms?: number
}

export interface DailyInsight {
  date: string
  facts: Record<string, any>
  summary: InsightSummary
  record?: Record<string, any>
}

export interface AlertGroup {
  channel_id: number
  channel_name: string
  type: string
  type_label: string
  severity: string
  count: number
  first_ts: number
  last_ts: number
  pending_count: number
  ack_status: string
  description: string
  advice: string
  event_ids: number[]
}

export interface AlertsAdviceResult {
  total_events: number
  group_count: number
  merged_events: number
  noise_reduction: number
  window_min: number
  summary_text: string
  groups: AlertGroup[]
  advice: InsightSummary & {
    per_group: Array<{
      channel_id: number
      channel_name: string
      type: string
      type_label: string
      count: number
      severity: string
      advice: string
    }>
  }
}

export interface DigestRecord {
  date: string
  summary: string
  mode: string
  pushed_at?: number | null
  push_status?: string
  push_detail?: string
  updated_at?: number
}

export interface IncidentBrief {
  id: number
  title: string
  summary: string
  channel_id: number
  channel_name: string
  type: string
  type_label: string
  severity: string
  status: string
  confidence: number
  first_ts: number
  last_ts: number
  event_count: number
  pending_count: number
  advice: string
  feedback_note: string
  confirmed_by?: number | null
  confirmed_at?: number | null
  evidence: { event_ids: number[]; recording_count: number }
  evidence_detail?: {
    events: Array<Record<string, any>>
    recordings: Array<Record<string, any>>
    confidence_reason: string
  }
  feedback_result?: {
    action: string
    status: string
    events_updated: number
    ack_status: string
  }
}

export interface InvestigateStep {
  step: number
  title: string
  tool: string
  params: Record<string, any>
  ok: boolean
  code: string
  row_count: number
  message?: string
}

export interface InvestigateResult {
  case_no: string
  question: string
  status: string
  read_only: boolean
  time_range: { start: number; end: number; label?: string }
  channel_scope?: number[]
  steps: InvestigateStep[]
  findings: Record<string, any>
  evidence: Record<string, any>
  conclusion: string
  created_at: number
}

export interface CaseBrief {
  case_no: string
  question: string
  status: string
  conclusion: string
  created_at: number
  updated_at?: number
  time_range?: { start: number; end: number; label?: string }
  steps?: InvestigateStep[]
  findings?: Record<string, any>
  evidence?: Record<string, any>
}

export interface SkillCheck {
  key: string
  title: string
  tool: string
  status: string
  detail: string
  ok: boolean
  code: string
}

export interface SkillPack {
  id: string
  name: string
  scene: string
  description: string
  step_count: number
  steps: Array<Record<string, any>>
}

export interface SkillRunResult {
  skill: { id: string; name: string; scene: string; description: string }
  status: string
  read_only: boolean
  time_range: { start: number; end: number; label: string }
  channel_ids: number[]
  checks: SkillCheck[]
  summary_text: string
  executed_at: number
}

export interface MemoryNote {
  id: number
  scene: string
  channel_id?: number | null
  note: string
  source: string
  updated_at: number
}

export interface ScenarioMemory {
  scene: string
  notes: MemoryNote[]
  incident_stats: Array<{
    channel_id: number
    channel_name: string
    type: string
    type_label: string
    confirmed: number
    rejected: number
    open: number
    closed: number
    false_positive_rate: number | null
  }>
  feedback_notes: Array<{
    incident_id: number
    channel_id: number
    channel_name: string
    type: string
    status: string
    note: string
    updated_at: number
  }>
  total_notes: number
}

export interface RuleVersion {
  id: number
  channel_id: number
  kind: string
  version: number
  is_current: boolean
  source: string
  note: string
  created_at: number
  snapshot: Record<string, any>
}

export interface ShadowRunResult {
  run_id: number
  channel_id: number
  kind: string
  kind_label: string
  candidate: Record<string, any>
  current: Record<string, any>
  time_range: { start: number; end: number }
  total_events: number
  current_triggered: number
  would_trigger: number
  suppressed: number
  delta_triggered: number
  delta_suppressed: number
  details: Array<{
    event_id: number
    ts: number
    type: string
    severity: string
    current_triggered: boolean
    candidate_triggered: boolean
    reason: string
  }>
  summary_text: string
  note: string
  created_at: number
}

export const insightsApi = {
  daily(date?: string): Promise<DailyInsight> {
    const q = date ? `?date=${encodeURIComponent(date)}` : ''
    return apiFetch<DailyInsight>('GET', `/api/insights/daily${q}`).then(unwrap)
  },
  dailyPolish(date?: string): Promise<DailyInsight> {
    return apiFetch<DailyInsight>('POST', '/api/insights/daily/polish', { date }).then(unwrap)
  },
  dailyPush(date?: string, polish = true): Promise<Record<string, any>> {
    return apiFetch<Record<string, any>>('POST', '/api/insights/daily/push', {
      date,
      polish,
    }).then(unwrap)
  },
  dailyHistory(limit = 14): Promise<{ items: DigestRecord[]; total: number }> {
    return apiFetch<{ items: DigestRecord[]; total: number }>(
      'GET',
      `/api/insights/daily/history?limit=${limit}`,
    ).then(unwrap)
  },
  alertsAdvice(payload: {
    start: number
    end: number
    window_min?: number
    channel_ids?: number[]
  }): Promise<AlertsAdviceResult> {
    return apiFetch<AlertsAdviceResult>('POST', '/api/insights/alerts/advice', payload).then(unwrap)
  },
  incidentsRefresh(payload: { start: number; end: number; window_min?: number }): Promise<any> {
    return apiFetch<any>('POST', '/api/incidents/refresh', payload).then(unwrap)
  },
  incidentsList(params: {
    status?: string
    channel_ids?: string
    start?: number
    end?: number
    limit?: number
  }): Promise<{ items: IncidentBrief[]; total: number }> {
    const qs = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') qs.set(k, String(v))
    })
    return apiFetch<{ items: IncidentBrief[]; total: number }>(
      'GET',
      `/api/incidents?${qs.toString()}`,
    ).then(unwrap)
  },
  incidentDetail(id: number): Promise<IncidentBrief> {
    return apiFetch<IncidentBrief>('GET', `/api/incidents/${id}`).then(unwrap)
  },
  incidentFeedback(id: number, action: 'confirm' | 'reject', note = ''): Promise<IncidentBrief> {
    return apiFetch<IncidentBrief>('POST', `/api/incidents/${id}/feedback`, {
      action,
      note,
    }).then(unwrap)
  },
  investigate(payload: {
    question: string
    start?: number
    end?: number
    channel_ids?: number[]
  }): Promise<InvestigateResult> {
    return apiFetch<InvestigateResult>('POST', '/api/agent/investigate', payload).then(unwrap)
  },
  cases(limit = 10): Promise<{ items: CaseBrief[]; total: number }> {
    return apiFetch<{ items: CaseBrief[]; total: number }>(
      'GET',
      `/api/agent/cases?limit=${limit}`,
    ).then(unwrap)
  },
  caseDetail(caseNo: string): Promise<CaseBrief> {
    return apiFetch<CaseBrief>('GET', `/api/agent/cases/${encodeURIComponent(caseNo)}`).then(unwrap)
  },
  caseStatus(caseNo: string, action: 'confirm' | 'close'): Promise<CaseBrief> {
    return apiFetch<CaseBrief>(
      'POST',
      `/api/agent/cases/${encodeURIComponent(caseNo)}/status`,
      { action },
    ).then(unwrap)
  },
}

export const skillsApi = {
  list(): Promise<{ items: SkillPack[]; total: number }> {
    return apiFetch<{ items: SkillPack[]; total: number }>('GET', '/api/skills').then(unwrap)
  },
  run(
    id: string,
    payload: { channel_ids?: number[]; start?: number; end?: number } = {},
  ): Promise<SkillRunResult> {
    return apiFetch<SkillRunResult>(
      'POST',
      `/api/skills/${encodeURIComponent(id)}/run`,
      payload,
    ).then(unwrap)
  },
  memory(scene?: string): Promise<ScenarioMemory> {
    const q = scene ? `?scene=${encodeURIComponent(scene)}` : ''
    return apiFetch<ScenarioMemory>('GET', `/api/skills/memory${q}`).then(unwrap)
  },
  addMemory(payload: { scene: string; note: string; channel_id?: number }): Promise<MemoryNote> {
    return apiFetch<MemoryNote>('POST', '/api/skills/memory', payload).then(unwrap)
  },
}

export const rulesApi = {
  versions(kind: string, channelId: number): Promise<{
    channel_id: number
    kind: string
    kind_label: string
    current_version: number
    items: RuleVersion[]
    total: number
  }> {
    return apiFetch<any>('GET', `/api/rules/${kind}/${channelId}/versions`).then(unwrap)
  },
  shadow(
    kind: string,
    channelId: number,
    payload: { candidate: Record<string, any>; start: number; end: number; note?: string },
  ): Promise<ShadowRunResult> {
    return apiFetch<ShadowRunResult>(
      'POST',
      `/api/rules/${kind}/${channelId}/shadow`,
      payload,
    ).then(unwrap)
  },
  shadowRuns(kind: string, channelId: number, limit = 10): Promise<any> {
    return apiFetch<any>(
      'GET',
      `/api/rules/${kind}/${channelId}/shadow-runs?limit=${limit}`,
    ).then(unwrap)
  },
  rollback(
    kind: string,
    channelId: number,
    payload: { version_id: number; confirm_text: string; note?: string },
  ): Promise<any> {
    return apiFetch<any>(
      'POST',
      `/api/rules/${kind}/${channelId}/rollback`,
      payload,
    ).then(unwrap)
  },
}

export const searchApi = {
  search(params: {
    q: string
    start?: number
    end?: number
    channel_ids?: string
    kinds?: string
    limit?: number
  }): Promise<any> {
    const qs = new URLSearchParams({ q: params.q })
    if (params.start !== undefined) qs.set('start', String(params.start))
    if (params.end !== undefined) qs.set('end', String(params.end))
    if (params.channel_ids) qs.set('channel_ids', params.channel_ids)
    if (params.kinds) qs.set('kinds', params.kinds)
    if (params.limit !== undefined) qs.set('limit', String(params.limit))
    return apiFetch<any>('GET', `/api/search?${qs.toString()}`).then(unwrap)
  },
  smartExport(payload: Record<string, any>): Promise<any> {
    return apiFetch<any>('POST', '/api/records/smart-export', payload).then(unwrap)
  },
}
