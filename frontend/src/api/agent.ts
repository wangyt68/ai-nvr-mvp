import { apiFetch, genIdempotencyKey } from './client'
import type {
  AiServiceStatus,
  ApiResponse,
  CapabilityGuide,
  ChatRequest,
  ConfirmRequest,
  DryRunRequest,
  QuerySummaryData,
  ResultSummaryData,
  UndoCandidatesData,
  UndoRequest,
} from '@/types/api'

/**
 * Agent 对话与工具接口（MVP-02 §8.3-B / §8.6）
 * 注意：这些端点需保留原始 ApiResponse（含 status/code/data/audited），
 * 由对话面板按 12 态矩阵与卡片 A~F 契约渲染，不可直接 unwrap 丢掉结构化信息。
 */
export const agentApi = {
  chat(payload: ChatRequest): Promise<ApiResponse<unknown>> {
    return apiFetch('POST', '/api/agent/chat', payload)
  },

  confirm(payload: ConfirmRequest): Promise<ApiResponse<unknown>> {
    return apiFetch('POST', '/api/agent/confirm', payload, {
      idempotencyKey: genIdempotencyKey('confirm'),
    })
  },

  dryRun(payload: DryRunRequest): Promise<ApiResponse<unknown>> {
    return apiFetch('POST', '/api/agent/dry-run', payload)
  },

  undo(payload: UndoRequest): Promise<ApiResponse<unknown>> {
    return apiFetch('POST', '/api/agent/undo', payload, {
      idempotencyKey: genIdempotencyKey('undo'),
    })
  },

  /** 可撤销操作列表（本人仍有效的快照，最近优先） */
  undoCandidates(): Promise<ApiResponse<UndoCandidatesData>> {
    return apiFetch<UndoCandidatesData>('GET', '/api/agent/undo/candidates')
  },

  /** 操作结果摘要第二段：按已落库回执换取 AI 改写；失败静默保留模板（不报错、不重试） */
  resultSummary(sessionId: string, requestId: string): Promise<ApiResponse<ResultSummaryData>> {
    return apiFetch<ResultSummaryData>('POST', '/api/agent/result-summary', {
      session_id: sessionId,
      request_id: requestId,
    })
  },

  /** 查询一句话结论第二段：按已落库查询结果换取 AI 结论；失败静默保留确定性模板 */
  querySummary(sessionId: string, requestId: string): Promise<ApiResponse<QuerySummaryData>> {
    return apiFetch<QuerySummaryData>('POST', '/api/agent/query-summary', {
      session_id: sessionId,
      request_id: requestId,
    })
  },

  toolsSchema(): Promise<ApiResponse<unknown>> {
    return apiFetch('GET', '/api/agent/tools/schema')
  },

  invokeTool(tool: string, params: Record<string, unknown>, dryRun = false): Promise<ApiResponse<unknown>> {
    return apiFetch('POST', '/api/agent/tools/invoke', { tool, params, dry_run: dryRun }, {
      idempotencyKey: genIdempotencyKey('tool-invoke'),
    })
  },

  history(sessionId: string): Promise<ApiResponse<unknown>> {
    return apiFetch('GET', `/api/agent/sessions/${encodeURIComponent(sessionId)}/history`)
  },

  capabilityGuide(): Promise<ApiResponse<CapabilityGuide>> {
    return apiFetch<CapabilityGuide>('GET', '/api/agent/capability-guide')
  },

  status(): Promise<ApiResponse<AiServiceStatus>> {
    return apiFetch<AiServiceStatus>('GET', '/api/agent/status')
  },
}
