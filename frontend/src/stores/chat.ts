import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { agentApi } from '@/api/agent'
import { ApiError } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import type {
  ActionItem,
  AiAnswer,
  AiServiceStatus,
  ApiResponse,
  CapabilityGuide,
  ChatCard,
  ChatMessage,
  ConfirmCard,
  DryRunImpact,
  ImpactDiff,
  ParsedIntent,
  QueryResult,
  Receipt,
  ResultSummary,
  UndoCandidate,
  UndoCandidatesData,
} from '@/types/api'
import { presentationFor } from '@/utils/error-map'
import { loadDraft, saveDraft } from '@/utils/auth'

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)

/** 查询类工具：其执行回执以卡片 E 表格呈现，不再单独展示「操作成功」回执 */
const QUERY_TOOL_SET = new Set(['channel.list', 'device.status', 'storage.status', 'event.query', 'record.query'])

function extractReceipts(d: unknown): Receipt[] | undefined {
  if (Array.isArray(d)) return d as Receipt[]
  if (isObj(d) && Array.isArray(d.receipts)) return d.receipts as Receipt[]
  return undefined
}

/** 归一化服务端下发的摘要/结论对象（result_summary 与 query_summary 同构） */
function normalizeSummary(raw: unknown): ResultSummary | undefined {
  if (!isObj(raw) || typeof raw.text !== 'string' || !raw.text.trim()) return undefined
  return {
    text: raw.text.trim(),
    mode: raw.mode === 'llm' ? 'llm' : 'template',
    status: raw.status === 'pending' ? 'pending' : raw.status === 'unavailable' ? 'unavailable' : 'final',
    provider: typeof raw.provider === 'string' ? raw.provider : '',
    model: typeof raw.model === 'string' ? raw.model : '',
    latency_ms: typeof raw.latency_ms === 'number' ? raw.latency_ms : 0,
    grounded: raw.grounded === true,
    notice: typeof raw.notice === 'string' ? raw.notice : '',
  }
}

/** 提取操作结果摘要（回执卡顶部的口述层；独立于 data.answer，绝不走 AnswerCard 分支） */
function extractResultSummary(d: unknown): ResultSummary | undefined {
  if (!isObj(d)) return undefined
  return normalizeSummary(d.result_summary)
}

/** 提取查询一句话结论（查询表格卡顶部；独立于 result_summary / answer） */
function extractQuerySummary(d: unknown): ResultSummary | undefined {
  if (!isObj(d)) return undefined
  return normalizeSummary(d.query_summary)
}

/**
 * 提取查询结果表格：优先 data.query_results（一句话多查询），
 * 其次 data.query_result（单查询契约），兼容 data 顶层直接为 columns/rows 的旧形态。
 */
function extractQueryResults(d: unknown): QueryResult[] {
  if (!isObj(d)) return []
  const list: QueryResult[] = []
  const push = (q: unknown): void => {
    if (isObj(q) && Array.isArray(q.columns) && Array.isArray(q.rows)) list.push(q as unknown as QueryResult)
  }
  if (Array.isArray(d.query_results)) d.query_results.forEach(push)
  if (list.length === 0 && d.query_result !== undefined) push(d.query_result)
  if (list.length === 0 && Array.isArray(d.columns) && Array.isArray(d.rows)) push(d)
  return list
}

const FALLBACK_GUIDE: CapabilityGuide = {
  example_commands: [
    '现在有几路离线？',
    '把 2 号和 5 号分屏显示',
    '把 1 号通道改名为『大门东侧』',
    '回放昨天 15:00 到 16:00 的 3 号通道',
  ],
  allowed_categories: ['query_status', 'preview_playback', 'config_rename_policy', 'config_alarm_rule'],
}

let seq = 0
function uid(prefix: string): string {
  seq += 1
  return `${prefix}-${Date.now()}-${seq}`
}

function newSessionId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) return crypto.randomUUID()
  return `sess-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
}

/**
 * 从响应中提取一次性确认凭据。
 * 后端约定：中风险批量 → data.confirm_token（平铺）+ data.confirm_card.confirm_token（嵌套，兜底）；
 * 高危 dry-run → data.dry_run_token（顶层，不嵌套）；同时兼容 data.dry_run.dry_run_token 与 details.confirm_token。
 */
function extractConfirmToken(res: ApiResponse<unknown>): string | undefined {
  const d = res.data
  if (isObj(d)) {
    if (typeof d.confirm_token === 'string' && d.confirm_token) return d.confirm_token
    if (isObj(d.confirm_card) && typeof d.confirm_card.confirm_token === 'string' && d.confirm_card.confirm_token) {
      return d.confirm_card.confirm_token
    }
    if (typeof d.dry_run_token === 'string' && d.dry_run_token) return d.dry_run_token
    if (isObj(d.dry_run) && typeof d.dry_run.dry_run_token === 'string') return d.dry_run.dry_run_token
  }
  if (isObj(res.details) && typeof res.details.confirm_token === 'string') return res.details.confirm_token
  return undefined
}

/** 归一化中风险确认卡片（后端返回 ConfirmCard 或仅含 actions 的等价结构） */
function normalizeMediumConfirmCard(d: unknown, roleIsAdmin: boolean): ConfirmCard | undefined {
  if (!isObj(d)) return undefined
  const isCardShape = 'risk_level' in d || 'actions' in d
  if (!isCardShape || !Array.isArray(d.actions)) return undefined
  return {
    risk_level: 'medium',
    is_admin: typeof d.is_admin === 'boolean' ? d.is_admin : roleIsAdmin,
    actions: d.actions as ActionItem[],
    dry_run: isObj(d.dry_run) ? (d.dry_run as unknown as DryRunImpact) : null,
    confirm_text_required: typeof d.confirm_text_required === 'string' ? d.confirm_text_required : null,
    undo_available: typeof d.undo_available === 'boolean' ? d.undo_available : false,
    undo_unavailable_reason: typeof d.undo_unavailable_reason === 'string' ? d.undo_unavailable_reason : null,
    zero_side_effect_on_cancel: typeof d.zero_side_effect_on_cancel === 'boolean' ? d.zero_side_effect_on_cancel : true,
    audited: typeof d.audited === 'boolean' ? d.audited : true,
    impact_diff: isObj(d.impact_diff) ? (d.impact_diff as unknown as ImpactDiff) : null,
  }
}

/**
 * 归一化高危 confirm + dry-run 影响预览。
 * 后端约定：影响清单与 dry_run_token 直接位于 data 顶层（DryRunImpact 字段顶上展开），
 * 同时兼容 data.dry_run 嵌套形态。
 */
function normalizeHighRiskCard(d: unknown, roleIsAdmin: boolean): ConfirmCard | undefined {
  if (!isObj(d)) return undefined
  const nested = isObj(d.dry_run) ? (d.dry_run as unknown as DryRunImpact) : undefined
  const topLevel =
    'dry_run_token' in d || 'affected_channels' in d || 'data_volume' in d || 'detail_list' in d
      ? (d as unknown as DryRunImpact)
      : undefined
  const dryRun = nested ?? topLevel
  if (!dryRun) return undefined

  const isAdmin = typeof d.is_admin === 'boolean' ? d.is_admin : roleIsAdmin
  const rawActions = Array.isArray(d.actions) ? (d.actions as ActionItem[]) : []
  const operation = typeof d.operation === 'string' ? d.operation : String(d.operation || '')
  const affected = Array.isArray(dryRun.affected_channels) ? dryRun.affected_channels : []
  const actions: ActionItem[] = rawActions.length > 0
    ? rawActions
    : [{
        tool: operation || 'high_risk',
        params: {},
        risk_level: 'high',
        target_channels: affected,
        impact_channel_count: affected.length,
        description: operation,
      }]

  return {
    risk_level: 'high',
    is_admin: isAdmin,
    actions,
    dry_run: dryRun,
    confirm_text_required:
      typeof d.confirm_text_required === 'string' && d.confirm_text_required ? d.confirm_text_required : '确认执行',
    undo_available: false,
    undo_unavailable_reason: null,
    zero_side_effect_on_cancel:
      typeof d.zero_side_effect_on_cancel === 'boolean' ? d.zero_side_effect_on_cancel : true,
    audited: typeof d.audited === 'boolean' ? d.audited : true,
  }
}

export const useChatStore = defineStore('chat', () => {
  const auth = useAuthStore()
  const sessionId = ref(newSessionId())
  const messages = ref<ChatMessage[]>([])
  const loading = ref<'idle' | 'parsing' | 'executing'>('idle')
  const collapsed = ref(false)
  const draft = ref(loadDraft())
  const aiStatus = ref<AiServiceStatus>({ available: true, degraded: false, message: 'AI 助手就绪' })
  const guide = ref<CapabilityGuide>({ ...FALLBACK_GUIDE })
  const confirmToken = ref<string | undefined>(undefined)
  const lastSnapshotId = ref<string | null>(null)
  const lastUndoAvailable = ref(false)
  const lastUndoUnavailableReason = ref<string | null>(null)
  const undoCandidates = ref<UndoCandidate[]>([])
  /** 记录最近一次用户指令，供「重试（重发指令）」重新发起 */
  const lastInstruction = ref('')
  const lastExecutingCardId = ref<string | null>(null)
  const statusNotice = ref('')

  const isBusy = computed(() => loading.value !== 'idle')
  const isAiUnavailable = computed(() => !aiStatus.value.available)
  const canSend = computed(() => aiStatus.value.available && !isBusy.value)

  function setDraft(text: string): void {
    draft.value = text
    saveDraft(text)
  }

  function pushUser(text: string): void {
    messages.value.push({
      id: uid('u'),
      role: 'user',
      text,
      time: Date.now(),
    })
  }

  function pushCard(card: Omit<ChatCard, 'id' | 'time'>): ChatCard {
    const full: ChatCard = { ...card, id: uid('c'), time: Date.now() }
    messages.value.push({ id: uid('m'), role: 'assistant', card: full, time: full.time || Date.now() })
    return full
  }

  /** 从回执中提取撤销凭据与可撤销状态（卡片 E 底部撤销入口依据） */
  function markUndoFromReceipts(receipts: Receipt[], status?: string): void {
    const snapshot = receipts.find((r) => r.snapshot_id)?.snapshot_id
    if (snapshot) lastSnapshotId.value = snapshot
    const undoable = receipts.some((r) => r.undo_available)
    const reason = receipts.find((r) => r.undo_unavailable_reason)?.undo_unavailable_reason || null
    lastUndoAvailable.value = status === 'UNDONE' ? false : undoable
    lastUndoUnavailableReason.value = reason
  }

  /** 第二段：按 request_id 换取 AI 摘要并原位替换回执卡摘要（失败静默保留模板，不提示错误） */
  async function upgradeResultSummary(requestId: string): Promise<void> {
    const sid = sessionId.value
    try {
      const res = await agentApi.resultSummary(sid, requestId)
      if (sid !== sessionId.value) return
      const next = res.code === 'OK' ? res.data?.result_summary : null
      if (!next || !next.text) {
        markSummaryUnavailable(requestId)
        return
      }
      for (const m of messages.value) {
        const c = m.card
        if (c && c.kind === 'receipts' && c.requestId === requestId && c.resultSummary) {
          c.resultSummary = next
        }
      }
    } catch {
      markSummaryUnavailable(requestId)
    }
  }

  function markSummaryUnavailable(requestId: string): void {
    for (const m of messages.value) {
      const c = m.card
      if (c && c.kind === 'receipts' && c.requestId === requestId && c.resultSummary?.status === 'pending') {
        c.resultSummary = { ...c.resultSummary, status: 'unavailable' }
      }
    }
  }

  /** 查询结论第二段：按 request_id 换取 AI 结论并原位替换表格卡结论（失败静默保留模板） */
  async function upgradeQuerySummary(requestId: string): Promise<void> {
    const sid = sessionId.value
    try {
      const res = await agentApi.querySummary(sid, requestId)
      if (sid !== sessionId.value) return
      const next = res.code === 'OK' ? res.data?.query_summary : null
      if (!next || !next.text) {
        markQuerySummaryUnavailable(requestId)
        return
      }
      for (const m of messages.value) {
        const c = m.card
        if (c && c.kind === 'query_result' && c.requestId === requestId && c.querySummary) {
          c.querySummary = next
        }
      }
    } catch {
      markQuerySummaryUnavailable(requestId)
    }
  }

  function markQuerySummaryUnavailable(requestId: string): void {
    for (const m of messages.value) {
      const c = m.card
      if (c && c.kind === 'query_result' && c.requestId === requestId && c.querySummary?.status === 'pending') {
        c.querySummary = { ...c.querySummary, status: 'unavailable' }
      }
    }
  }

  /** 回执卡统一构造：携带操作结果摘要；pending 时触发第二段升级（不阻塞主响应） */
  function pushReceiptCard(
    res: ApiResponse<unknown>,
    receipts: Receipt[],
    summary: ResultSummary | undefined,
    requestId: string | undefined,
  ): ChatCard {
    const card = pushCard({
      kind: 'receipts',
      status: res.status,
      code: res.code,
      message: res.message || '',
      audited: receipts.some((r) => r.audited) || res.audited,
      payload: receipts,
      resultSummary: summary,
      requestId,
    })
    if (summary && summary.status === 'pending' && requestId) {
      void upgradeResultSummary(requestId)
    }
    return card
  }

  /**
   * 统一响应 → 卡片 A~F 路由（对齐 MVP-02 §8.6 / MVP-01B §3.8 12 态矩阵）
   */
  function routeResponse(
    res: ApiResponse<unknown>,
  ): { card: ChatCard; action?: 'example' | 'channels' | 'retry' | 'storage' | 'login' | 'none' } {
    const d = res.data
    const token = extractConfirmToken(res)
    if (token) confirmToken.value = token

    // E-09 AI 不可用：仅禁用发送，不阻断传统 GUI
    if (res.code === 'AI_UNAVAILABLE' || res.status === 'REJECTED' && res.code === 'TOOL_TIMEOUT') {
      aiStatus.value = {
        available: res.code === 'AI_UNAVAILABLE' ? false : aiStatus.value.available,
        degraded: aiStatus.value.degraded,
        message: res.message || 'AI 助手正在恢复，录像与预览正常，您可继续使用传统界面',
      }
    }
    if (res.status === 'DEGRADED') {
      aiStatus.value = { ...aiStatus.value, degraded: true, available: true }
    }

    // 卡片 B：参数消歧反问（M7 禁止默认选中）
    if (res.status === 'NEEDS_CLARIFICATION' || res.code === 'AMBIGUOUS_CHANNEL' || res.code === 'AMBIGUOUS_TIME') {
      const payload = isObj(d) && 'candidates' in d ? (d as unknown as import('@/types/api').Clarification) : undefined
      if (payload) {
        return { card: pushCard({ kind: 'clarification', status: res.status, code: res.code, message: res.message, payload }) }
      }
    }

    // 通用 AI 问答（只读回答与操作指引，未执行任何操作）：data.answer.text
    if (isObj(d) && isObj(d.answer) && typeof d.answer.text === 'string' && d.answer.text.trim()) {
      const answer = d.answer as unknown as AiAnswer
      return {
        card: pushCard({
          kind: 'answer',
          status: res.status,
          code: res.code,
          message: res.message,
          audited: res.audited,
          payload: answer,
        }),
      }
    }

    // 卡片 D：高危二次确认；非管理员按 E-06/E-07 直接拒绝，不展示卡片 D
    if (res.status === 'DRY_RUN_REQUIRED' || res.code === 'DRY_RUN_REQUIRED') {
      const confirm = normalizeHighRiskCard(d, auth.isAdmin())
      if (confirm && confirm.is_admin === false) {
        return {
          card: pushCard({
            kind: 'alert',
            status: 'REJECTED',
            code: 'FORBIDDEN',
            message: '当前账号无此操作权限，请联系管理员',
            audited: res.audited ?? true,
          }),
        }
      }
      if (confirm) {
        // confirm_token 即 dry_run_token（data 顶层），由 extractConfirmToken 提取
        return { card: pushCard({ kind: 'confirm_high', status: res.status, code: res.code, message: res.message, confirmToken: token, payload: confirm }) }
      }
    }

    // 卡片 C：中风险批量确认 + 撤销入口
    // 兼容平铺（data.risk_level/actions）与嵌套（data.confirm_card.*）两种响应形态
    if (res.status === 'CONFIRM_REQUIRED' || res.code === 'CONFIRM_REQUIRED') {
      const cardSource = isObj(d) && isObj(d.confirm_card) ? d.confirm_card : d
      const confirm = normalizeMediumConfirmCard(cardSource, auth.isAdmin())
      if (confirm) {
        return { card: pushCard({ kind: 'confirm_medium', status: res.status, code: res.code, message: res.message, confirmToken: token, payload: confirm }) }
      }
    }

    // 卡片 E：查询类结构化回执（表格化 + caliber_note）
    // 支持一次响应多条查询（一句话多查询）；同批含执行类动作时先呈现执行回执，再呈现查询表格
    const receiptsCandidate = extractReceipts(d)
    const queryResults = extractQueryResults(d)
    const resultSummary = extractResultSummary(d)
    const querySummary = extractQuerySummary(d)
    const responseRequestId = res.request_id || undefined
    if (queryResults.length > 0) {
      const cards: ChatCard[] = []
      const actionReceipts = (receiptsCandidate || []).filter((r) => !QUERY_TOOL_SET.has(r.tool))
      if (actionReceipts.length > 0) {
        markUndoFromReceipts(actionReceipts, res.status)
        cards.push(pushReceiptCard(res, actionReceipts, resultSummary, responseRequestId))
      }
      queryResults.forEach((q, idx) => {
        // 多条查询时结论合并展示在首张表格卡顶部，且只有首张卡承接第二段升级
        const isFirst = idx === 0
        cards.push(pushCard({
          kind: 'query_result',
          status: res.status,
          code: res.code,
          message: res.message,
          audited: q.audited ?? res.audited,
          payload: q,
          requestId: isFirst ? responseRequestId : undefined,
          querySummary: isFirst ? querySummary : undefined,
        }))
      })
      if (querySummary && querySummary.status === 'pending' && responseRequestId) {
        void upgradeQuerySummary(responseRequestId)
      }
      return { card: cards[cards.length - 1] }
    }

    // 卡片 E：逐条执行回执（含 PARTIAL_SUCCESS / 失败即停 / 撤销标记）
    if (receiptsCandidate && receiptsCandidate.length > 0) {
      markUndoFromReceipts(receiptsCandidate, res.status)
      return {
        card: pushReceiptCard(res, receiptsCandidate, resultSummary, responseRequestId),
      }
    }

    // 卡片 A：解析结果 + 动作清单（三段式 understood / will_execute / risk_label）
    if (res.code === 'OK' && isObj(d) && Array.isArray(d.actions) && typeof d.understood === 'string') {
      return {
        card: pushCard({
          kind: 'parsed_intent',
          status: res.status,
          code: res.code,
          message: res.message,
          payload: d as unknown as ParsedIntent,
        }),
      }
    }

    // 卡片 F：异常提示 / 拒绝 / 拦截 / 撤销不可用（E-01~E-14）
    const pres = presentationFor(res.code, res.message)
    return {
      card: pushCard({
        kind: 'alert',
        status: res.status,
        code: res.code,
        message: res.message || pres.title,
        audited: res.audited,
      }),
      action: pres.action,
    }
  }

  async function init(): Promise<void> {
    try {
      const [guideRes, statusRes] = await Promise.all([
        agentApi.capabilityGuide(),
        agentApi.status(),
      ])
      if (guideRes.code === 'OK' && guideRes.data) guide.value = guideRes.data
      if (statusRes.code === 'OK' && statusRes.data) aiStatus.value = statusRes.data
    } catch {
      // AI 服务暂不可用时，仍以传统 GUI 与本地示例引导呈现（E-09）
      guide.value = { ...FALLBACK_GUIDE }
      aiStatus.value = { available: false, degraded: false, message: 'AI 助手正在恢复，录像与预览正常，您可继续使用传统界面' }
    }
  }

  async function refreshAiStatus(): Promise<void> {
    try {
      const res = await agentApi.status()
      if (res.code === 'OK' && res.data) {
        const wasUnavailable = !aiStatus.value.available
        aiStatus.value = res.data
        if (wasUnavailable && res.data.available && statusNotice.value) statusNotice.value = ''
      }
    } catch {
      aiStatus.value = { ...aiStatus.value, available: false, message: 'AI 助手正在恢复，录像与预览正常，您可继续使用传统界面' }
    }
  }

  async function send(text: string, channelRefs: number[] = [], mode: 'parse_only' | 'execute' = 'execute') {
    const trimmed = text.trim()
    if (!trimmed || !canSend.value) return
    setDraft('')
    lastInstruction.value = trimmed
    pushUser(trimmed)
    loading.value = 'parsing'
    try {
      const res = await agentApi.chat({ text: trimmed, session_id: sessionId.value, channel_refs: channelRefs, mode })
      const routed = routeResponse(res)
      if (routed.card.kind === 'confirm_medium' || routed.card.kind === 'confirm_high') lastExecutingCardId.value = routed.card.id
      return routed
    } catch (err) {
      const code = err instanceof ApiError ? err.code : 'INTERNAL_ERROR'
      const message = err instanceof ApiError ? err.message : 'AI 助手正在恢复，录像与预览正常，您可继续使用传统界面'
      return routeResponse({
        code,
        status: code === 'SESSION_EXPIRED' || code === 'UNAUTHORIZED' ? 'REJECTED' : 'REJECTED',
        message,
        request_id: err instanceof ApiError ? err.requestId : '',
        ts: Date.now(),
        audited: err instanceof ApiError ? err.audited : null,
      })
    } finally {
      loading.value = 'idle'
    }
  }

  /**
   * 中风险卡片 C 的确认 / 取消（对齐后端：取消 → POST /api/agent/confirm {action:"cancel"}，
   * 后端消费令牌、写审计并返回 403 HIGH_RISK_BLOCKED + data.zero_side_effect=true）。
   * 高危卡片 D 的取消为纯前端零副作用关闭，不调用任何端点，见 dismissHighRisk()。
   */
  async function confirm(action: 'confirm' | 'cancel', confirmText?: string, token?: string) {
    const tk = token || confirmToken.value
    if (!tk) return
    loading.value = 'executing'
    try {
      const res = await agentApi.confirm({ confirm_token: tk, confirm_text: confirmText, action })
      if (action === 'cancel') {
        const pres = presentationFor('HIGH_RISK_BLOCKED', res.message)
        const zeroSideEffect = isObj(res.data) && res.data.zero_side_effect === true
        return {
          card: pushCard({
            kind: 'alert',
            status: 'REJECTED',
            code: 'HIGH_RISK_BLOCKED',
            message: res.message || pres.title,
            audited: res.audited ?? zeroSideEffect,
          }),
        }
      }
      return routeResponse(res)
    } catch (err) {
      const code = err instanceof ApiError ? err.code : 'INTERNAL_ERROR'
      return routeResponse({
        code,
        status: 'REJECTED',
        message: err instanceof Error ? err.message : '操作未完成，请查看日志或联系管理员',
        request_id: err instanceof ApiError ? err.requestId : '',
        ts: Date.now(),
        audited: err instanceof ApiError ? err.audited : null,
      })
    } finally {
      loading.value = 'idle'
      confirmToken.value = undefined
    }
  }

  /**
   * 高危卡片 D 的取消：纯前端关闭，零副作用、不调用 /api/agent/confirm 或 /execute，
   * 因此不产生服务端审计记录（前端不展示「已记入审计」）。
   */
  function dismissHighRisk(): ChatCard {
    confirmToken.value = undefined
    return pushCard({
      kind: 'alert',
      status: 'REJECTED',
      code: 'HIGH_RISK_BLOCKED',
      message: '已取消，未做任何更改；本次取消未提交任何变更，可随时重新发起。',
      audited: false,
    })
  }

  /** 拉取本人仍可撤销的快照列表（最近优先），供用户选择撤销哪一步 */
  async function loadUndoCandidates(): Promise<void> {
    try {
      const res = await agentApi.undoCandidates()
      undoCandidates.value = (res.data as UndoCandidatesData | undefined)?.items || []
    } catch {
      undoCandidates.value = []
    }
  }

  /** 撤销上一步中风险操作；无快照/被覆盖/超期按 E-14 提示 */
  async function undo(snapshotId?: string) {
    const sid = snapshotId || lastSnapshotId.value
    if (!sid) {
      return {
        card: pushCard({
          kind: 'alert',
          status: 'REJECTED',
          code: 'UNDO_UNAVAILABLE',
          message: '该操作已无法自动撤销，请在传统界面手动调整',
          audited: false,
        }),
      }
    }
    loading.value = 'executing'
    try {
      const res = await agentApi.undo({ snapshot_id: sid })
      const routed = routeResponse(res)
      if (res.code === 'OK') {
        lastUndoAvailable.value = false
        lastSnapshotId.value = null
        undoCandidates.value = undoCandidates.value.filter((c) => c.snapshot_id !== sid)
      }
      return routed
    } catch (err) {
      const code = err instanceof ApiError ? err.code : 'UNDO_UNAVAILABLE'
      return routeResponse({
        code,
        status: 'REJECTED',
        message: err instanceof Error ? err.message : '该操作已无法自动撤销，请在传统界面手动调整',
        request_id: err instanceof ApiError ? err.requestId : '',
        ts: Date.now(),
      })
    } finally {
      loading.value = 'idle'
    }
  }

  /** E-10 / FR-17：重试 = 重新发送原指令（新请求，后端无 skip/retry 续接参数） */
  async function retry(): Promise<void> {
    if (!lastInstruction.value) return
    await send(lastInstruction.value)
  }

  function clear(): void {
    messages.value = []
    sessionId.value = newSessionId()
    confirmToken.value = undefined
    lastSnapshotId.value = null
    lastUndoAvailable.value = false
    lastUndoUnavailableReason.value = null
    undoCandidates.value = []
    lastInstruction.value = ''
    lastExecutingCardId.value = null
    statusNotice.value = ''
  }

  function toggleCollapsed(): void {
    collapsed.value = !collapsed.value
  }

  /** 供传统 GUI 联动（如 AI 要求跳转预览/回放） */
  const pendingNavigation = ref<{ page: string; channelIds?: number[]; layout?: number } | null>(null)
  function navigateTo(page: string, channelIds?: number[], layout?: number): void {
    pendingNavigation.value = { page, channelIds, layout }
  }
  function consumeNavigation(): { page: string; channelIds?: number[]; layout?: number } | null {
    const nav = pendingNavigation.value
    pendingNavigation.value = null
    return nav
  }

  return {
    sessionId,
    messages,
    loading,
    collapsed,
    draft,
    aiStatus,
    guide,
    confirmToken,
    lastSnapshotId,
    lastUndoAvailable,
    lastUndoUnavailableReason,
    undoCandidates,
    loadUndoCandidates,
    lastInstruction,
    lastExecutingCardId,
    statusNotice,
    isBusy,
    isAiUnavailable,
    canSend,
    pendingNavigation,
    setDraft,
    init,
    refreshAiStatus,
    send,
    confirm,
    dismissHighRisk,
    undo,
    retry,
    clear,
    toggleCollapsed,
    navigateTo,
    consumeNavigation,
  }
})
