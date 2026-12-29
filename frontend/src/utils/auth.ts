import type { Capability, RoleCode } from '@/types/business'

/** access_token 仅存内存：禁止 localStorage / sessionStorage 明文持久化敏感凭据（MVP-02 §5） */
let memoryAccessToken = ''

export function getAccessToken(): string {
  return memoryAccessToken
}

export function setAccessToken(token: string): void {
  memoryAccessToken = token
}

export function clearAccessToken(): void {
  memoryAccessToken = ''
}

/** 前端仅做展示层收敛（隐藏/禁用入口），最终权限以后端裁决为准（FR-06 / 反模式门禁） */
export function hasCapability(role: RoleCode | undefined, capabilities: Capability[] | undefined, cap: Capability): boolean {
  if (!role) return false
  if (capabilities && capabilities.length > 0) return capabilities.includes(cap)
  if (role === 'admin') return true
  if (role === 'operator') return cap === 'preview' || cap === 'playback' || cap === 'config'
  return cap === 'preview'
}

export function isAdmin(role?: RoleCode): boolean {
  return role === 'admin'
}

/** 对话草稿保留（E-13 会话超时后重登回填；仅存非敏感草稿文本） */
const DRAFT_KEY = 'ai-nvr:chat-draft'

export function saveDraft(text: string): void {
  if (text) sessionStorage.setItem(DRAFT_KEY, text)
  else sessionStorage.removeItem(DRAFT_KEY)
}

export function loadDraft(): string {
  return sessionStorage.getItem(DRAFT_KEY) || ''
}

export function clearDraft(): void {
  sessionStorage.removeItem(DRAFT_KEY)
}
