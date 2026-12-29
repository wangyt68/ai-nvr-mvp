/** 前端 CSV 生成与下载（后端未提供 /api/audit-logs/export，由前端聚合分页接口后本地导出） */

export interface CsvColumn<T> {
  label: string
  value: (row: T) => string | number | boolean | null | undefined
}

function escapeCell(raw: string | number | boolean | null | undefined): string {
  if (raw == null) return ''
  let text = String(raw)
  // 防 CSV 公式注入：以 = + - @ 开头的内容前置单引号
  if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`
  if (/[",\r\n]/.test(text)) return `"${text.replace(/"/g, '""')}"`
  return text
}

export function buildCsv<T>(rows: T[], columns: CsvColumn<T>[]): string {
  const header = columns.map((c) => escapeCell(c.label)).join(',')
  const body = rows.map((row) => columns.map((c) => escapeCell(c.value(row))).join(','))
  return [header, ...body].join('\r\n')
}

export function downloadCsv(filename: string, csv: string): void {
  // BOM 便于 Excel 正确识别 UTF-8 中文
  const blob = new Blob([`\ufeff${csv}`], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  URL.revokeObjectURL(url)
}
