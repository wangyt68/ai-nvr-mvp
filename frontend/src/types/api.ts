/** 统一返回体与对话卡片结构化契约（严格对齐 MVP-02 §8.1/§8.4/§8.6 与后端 shared/schemas/api.py） */

export type ApiStatus =
  | 'SUCCEEDED'
  | 'NEEDS_CLARIFICATION'
  | 'CONFIRM_REQUIRED'
  | 'DRY_RUN_REQUIRED'
  | 'PARTIAL_SUCCESS'
  | 'UNDONE'
  | 'DEGRADED'
  | 'REJECTED'

export type RiskLevel = 'low' | 'medium' | 'high'

export type WhitelistTool =
  | 'channel.list'
  | 'device.status'
  | 'storage.status'
  | 'event.query'
  | 'record.query'
  | 'preview.set_layout'
  | 'preview.open'
  | 'playback.open'
  | 'channel.rename'
  | 'record.set_policy'
  | 'event.set_rule'

/** §8.1 统一返回体 */
export interface ApiResponse<T = unknown> {
  code: string
  status: ApiStatus
  message: string
  data?: T
  details?: unknown
  request_id: string
  ts: number
  audited?: boolean | null
}

export interface ActionItem {
  tool: WhitelistTool | string
  params: Record<string, unknown>
  risk_level: RiskLevel
  target_channels: number[]
  impact_channel_count: number
  description: string
}

/** 卡片 A：解析结果 + 动作清单 */
export interface ParsedIntent {
  understood: string
  will_execute: string
  risk_label: RiskLevel
  actions: ActionItem[]
  impact_summary: string
  basis: string
  parser_version: string
  prompt_version: string
  confidence: number
}

export interface ClarificationCandidate {
  channel_id: number
  alias: string
  status: 'online' | 'offline'
  authorized: boolean
}

/** 卡片 B：参数消歧反问 */
export interface Clarification {
  reason: 'AMBIGUOUS_CHANNEL' | 'AMBIGUOUS_TIME'
  prompt: string
  candidates: ClarificationCandidate[]
}

/** 卡片 D：dry-run 影响预览（来自后端，前端不自行估算） */
export interface DryRunImpact {
  operation: string
  affected_channels: number[]
  time_range: { start: number; end: number }
  data_volume: string
  detail_list: Record<string, unknown>[]
  dry_run_token: string
}

/** 卡片 E：逐条执行回执 */
export interface Receipt {
  action_index: number
  tool: string
  result: 'success' | 'failed' | 'not_executed' | 'rejected' | 'undone'
  code: string
  message: string
  suggestion?: string | null
  fail_fast: boolean
  audited: boolean
  undo_available: boolean
  undo_unavailable_reason?: string | null
  snapshot_id?: string | null
}

/** 卡片 C / D：确认卡片 */
/** 可撤销快照条目（仅本人、仍有效） */
export interface UndoCandidate {
  snapshot_id: string
  tool: string
  action_label: string
  entity: string
  channel_ids: number[]
  channel_labels: string[]
  created_at: number
  expires_at: number
}
export interface UndoCandidatesData {
  items: UndoCandidate[]
  total: number
}

/** 确认卡变更前后差异（展示层；由服务端按当前配置与待执行参数计算，不写库） */
export interface ImpactChange {
  label: string
  before: string
  after: string
}
export interface ImpactDiffItem {
  channel_id: number
  channel_name: string
  changes: ImpactChange[]
}
export interface ImpactDiff {
  entity?: string
  items: ImpactDiffItem[]
  unchanged?: boolean
}

export interface ConfirmCard {
  risk_level: 'medium' | 'high'
  is_admin: boolean
  actions: ActionItem[]
  dry_run?: DryRunImpact | null
  impact_diff?: ImpactDiff | null
  confirm_text_required?: string | null
  undo_available: boolean
  undo_unavailable_reason?: string | null
  zero_side_effect_on_cancel: boolean
  audited: boolean
}

/** 卡片 E：查询类结构化回执 */
export interface QueryResult {
  tool: string
  columns: string[]
  rows: Record<string, unknown>[]
  caliber_note: string
  audited: boolean
}

/** 卡片 F：可执行性引导 */
export interface CapabilityGuide {
  example_commands: string[]
  allowed_categories: ('query_status' | 'preview_playback' | 'config_rename_policy' | 'config_alarm_rule')[]
}

/** E-09 顶栏黄条 */
export interface AiServiceStatus {
  available: boolean
  degraded: boolean
  message: string
}

/** 请求体契约 */
export interface ChatRequest {
  text: string
  session_id: string
  channel_refs?: number[]
  mode?: 'parse_only' | 'execute'
}

export interface ConfirmRequest {
  confirm_token: string
  confirm_text?: string
  action: 'confirm' | 'cancel'
}

export interface DryRunRequest {
  tool: string
  params?: Record<string, unknown>
}

export interface UndoRequest {
  snapshot_id: string
}

/** 通用 AI 问答回答（仅信息与指引，不执行任何操作） */
export interface AiAnswer {
  text: string
  provider?: string
  model?: string
  mode?: 'qa'
  grounded?: boolean
  data_used?: string[]
  latency_ms?: number
  notice?: string
}

/** 操作结果摘要（回执的口述层：只复述回执事实，不改变成败判定与前端状态） */
export interface ResultSummary {
  text: string
  mode: 'template' | 'llm'
  status: 'pending' | 'final' | 'unavailable'
  provider?: string
  model?: string
  latency_ms?: number
  grounded?: boolean
  notice?: string
}

/** 操作结果摘要第二段响应（data） */
export interface ResultSummaryData {
  result_summary: ResultSummary | null
}

/** 查询一句话结论（表格卡顶部的口述层：只复述只读查询结果，字段与 ResultSummary 同构） */
export type QuerySummary = ResultSummary

/** 查询一句话结论第二段响应（data） */
export interface QuerySummaryData {
  query_summary: QuerySummary | null
}

/** 对话卡片联合类型，用于消息流判别 */
export type ChatCardKind =
  | 'parsed_intent'
  | 'clarification'
  | 'confirm_medium'
  | 'confirm_high'
  | 'receipts'
  | 'query_result'
  | 'answer'
  | 'alert'
  | 'guide'

export interface ChatCard {
  id: string
  kind: ChatCardKind
  requestId?: string
  status?: ApiStatus
  code?: string
  message?: string
  audited?: boolean | null
  payload?:
    | ParsedIntent
    | Clarification
    | ConfirmCard
    | Receipt[]
    | QueryResult
    | AiAnswer
    | CapabilityGuide
    | AiServiceStatus
  /** 回执卡的操作结果摘要（仅 kind='receipts'） */
  resultSummary?: ResultSummary
  /** 查询表格卡的一句话结论（仅 kind='query_result' 的首张卡） */
  querySummary?: QuerySummary
  /** 关联确认/撤销凭据（由后端下发或前端按响应保存） */
  confirmToken?: string
  time?: number
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  text?: string
  card?: ChatCard
  time: number
}
