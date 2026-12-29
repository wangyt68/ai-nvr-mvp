import type { ApiResponse } from '@/types/api'
import { clearAccessToken, getAccessToken, setAccessToken } from '@/utils/auth'

/** 统一 API 错误（携带 §8.1 全字段与 §8.2 错误码，禁止「系统繁忙」掩盖具体原因） */
export class ApiError extends Error {
  readonly code: string
  readonly status: string
  readonly details?: unknown
  readonly requestId: string
  readonly ts: number
  readonly audited?: boolean | null
  readonly httpStatus: number
  readonly data?: unknown

  constructor(res: Partial<ApiResponse> & { httpStatus?: number }) {
    super(res.message || '操作未完成，请查看日志或联系管理员')
    this.name = 'ApiError'
    this.code = res.code || 'INTERNAL_ERROR'
    this.status = res.status || 'REJECTED'
    this.details = res.details
    this.requestId = res.request_id || ''
    this.ts = res.ts || Date.now()
    this.audited = res.audited
    this.httpStatus = res.httpStatus || 500
    this.data = res.data
  }
}

export interface RequestOptions {
  /** 跳过后端的 401 refresh 流程（用于 login / refresh / 公开端点） */
  skipAuthRefresh?: boolean
  /** 幂等键（写操作，MVP-02 §8.1 / §10.4） */
  idempotencyKey?: string
  /** 透传自定义头 */
  headers?: Record<string, string>
  /** 中止信号 */
  signal?: AbortSignal
}

let onSessionExpiredHandler: ((message: string) => void) | null = null

export function registerSessionExpiredHandler(fn: (message: string) => void): void {
  onSessionExpiredHandler = fn
}

let refreshInFlight: Promise<string | null> | null = null

function isApiResponse(value: unknown): value is ApiResponse {
  return typeof value === 'object' && value !== null && 'code' in value && 'status' in value
}

/** 刷新 access_token；refresh_token 通过 HttpOnly Cookie 自动携带（MVP-02 §5） */
async function refreshAccessToken(): Promise<string | null> {
  if (refreshInFlight) return refreshInFlight
  refreshInFlight = (async () => {
    try {
      const resp = await fetch('/api/auth/refresh', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      })
      const body: unknown = await resp.json().catch(() => null)
      if (!resp.ok || !isApiResponse(body) || body.code !== 'OK') {
        return null
      }
      const token = (body.data as { access_token?: string } | undefined)?.access_token
      if (!token) return null
      setAccessToken(token)
      return token
    } catch {
      return null
    } finally {
      refreshInFlight = null
    }
  })()
  return refreshInFlight
}

const PUBLIC_PATHS = ['/api/auth/login', '/api/auth/refresh', '/api/system/health', '/api/system/bootstrap']

/**
 * 底层请求：统一解析 §8.1 返回体，401 自动 refresh 并重试一次。
 * 业务错误（含 409 消歧/确认、403 拒绝、207 部分成功）以 ApiResponse 原样返回，
 * 供对话卡片按 code/status/data 渲染；CRUD 场景可用 unwrap() 抛 ApiError。
 */
export async function apiFetch<T = unknown>(
  method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE',
  path: string,
  body?: unknown,
  options: RequestOptions = {},
): Promise<ApiResponse<T>> {
  const buildHeaders = (): Record<string, string> => {
    const headers: Record<string, string> = {
      Accept: 'application/json',
      ...options.headers,
    }
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    const token = getAccessToken()
    if (token) headers.Authorization = `Bearer ${token}`
    if (options.idempotencyKey) headers['Idempotency-Key'] = options.idempotencyKey
    return headers
  }

  const doFetch = async (): Promise<{ resp: Response; parsed: unknown }> => {
    const resp = await fetch(path, {
      method,
      credentials: 'include', // HttpOnly refresh_token Cookie 透传
      headers: buildHeaders(),
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: options.signal,
    })
    const parsed: unknown = await resp.json().catch(() => null)
    return { resp, parsed }
  }

  let { resp, parsed } = await doFetch()

  // 401 自动 refresh（一次），成功后重放原请求
  const isPublic = PUBLIC_PATHS.some((p) => path.startsWith(p))
  if (resp.status === 401 && !isPublic && !options.skipAuthRefresh) {
    const newToken = await refreshAccessToken()
    if (newToken) {
      ;({ resp, parsed } = await doFetch())
    } else {
      clearAccessToken()
      const msg = isApiResponse(parsed) ? parsed.message : '登录已超时，请重新登录后继续'
      onSessionExpiredHandler?.(msg)
      throw new ApiError(
        isApiResponse(parsed)
          ? { ...parsed, httpStatus: 401 }
          : { code: 'SESSION_EXPIRED', status: 'REJECTED', message: msg, httpStatus: 401 },
      )
    }
  }

  const normalized: ApiResponse<T> = isApiResponse(parsed)
    ? (parsed as ApiResponse<T>)
    : {
        code: resp.ok ? 'OK' : 'INTERNAL_ERROR',
        status: resp.ok ? 'SUCCEEDED' : 'REJECTED',
        message: resp.ok ? '操作成功' : '操作未完成，请查看日志或联系管理员',
        data: undefined,
        request_id: '',
        ts: Date.now(),
      }

  if (resp.status === 401 && !isPublic && normalized.code !== 'SESSION_EXPIRED' && normalized.code !== 'UNAUTHORIZED') {
    clearAccessToken()
    onSessionExpiredHandler?.(normalized.message || '登录已超时，请重新登录后继续')
  }

  return normalized
}

/** 业务成功断言：非 OK 时抛 ApiError（携带具体原因与审计标记） */
export function unwrap<T = any>(res: ApiResponse<unknown>): T {
  if (res.code !== 'OK') throw new ApiError({ ...res, httpStatus: 500 })
  return res.data as T
}

export function genIdempotencyKey(prefix = 'req'): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
}
