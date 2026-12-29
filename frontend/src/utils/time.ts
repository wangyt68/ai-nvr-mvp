/** 时间工具：后端时间戳统一为 epoch ms (UTC)，UI 转本地时区（MVP-02 §8.1） */

const pad = (n: number) => String(n).padStart(2, '0')

export function formatDateTime(ms?: number | null): string {
  if (ms == null || Number.isNaN(ms)) return '—'
  const d = new Date(ms)
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

export function formatTimeShort(ms?: number | null): string {
  if (ms == null || Number.isNaN(ms)) return '—'
  const d = new Date(ms)
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

export function formatClock(ms?: number | null): string {
  if (ms == null || Number.isNaN(ms)) return '—'
  const d = new Date(ms)
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function formatDurationHours(hours?: number | null): string {
  if (hours == null || Number.isNaN(hours)) return '—'
  return `${Number(hours).toFixed(1)} 小时`
}

/** 默认近 N 小时的时间区间（epoch ms） */
export function recentRange(hours: number): { start: number; end: number } {
  const end = Date.now()
  return { start: end - hours * 3600 * 1000, end }
}

/** 将 datetime-local 值（YYYY-MM-DDTHH:mm）转本地 epoch ms */
export function localInputToMs(value: string): number {
  if (!value) return 0
  return new Date(value).getTime()
}

/** 将 epoch ms 转 datetime-local 输入值 */
export function msToLocalInput(ms: number): string {
  const d = new Date(ms)
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}
