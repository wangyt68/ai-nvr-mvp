import type { RiskLevel } from '@/types/api'

/** 风险三重编码：颜色 + 图标 + 文字（MVP-01B §5.2 / §7.3，禁止仅用颜色区分） */
export interface RiskPresentation {
  label: string
  badge: string
  icon: string
  colorVar: string
  softVar: string
  hint: string
}

export const RISK_PRESENTATION: Record<RiskLevel, RiskPresentation> = {
  low: {
    label: '低风险',
    badge: '低风险 · 直接执行',
    icon: '✓',
    colorVar: 'var(--risk-low)',
    softVar: 'var(--risk-low-soft)',
    hint: '查询/预览/回放/布局，校验权限后直接执行',
  },
  medium: {
    label: '中风险',
    badge: '中风险 · 可撤销',
    icon: '!',
    colorVar: 'var(--risk-medium)',
    softVar: 'var(--risk-medium-soft)',
    hint: '改名/录像策略/布防规则，展示动作清单后执行，可一键撤销',
  },
  high: {
    label: '高风险',
    badge: '高风险 · 需二次确认',
    icon: '⚠',
    colorVar: 'var(--risk-high)',
    softVar: 'var(--risk-high-soft)',
    hint: '不可逆操作，需管理员 + 二次确认 + dry-run 影响预览',
  },
}

export function highestRisk(levels: RiskLevel[]): RiskLevel {
  const order: RiskLevel[] = ['low', 'medium', 'high']
  let result: RiskLevel = 'low'
  for (const level of levels) {
    if (order.indexOf(level) > order.indexOf(result)) result = level
  }
  return result
}

export const RECEIPT_PRESENTATION: Record<
  string,
  { label: string; icon: string; tone: 'success' | 'error' | 'warning' | 'info' }
> = {
  success: { label: '成功', icon: '✓', tone: 'success' },
  failed: { label: '失败', icon: '✗', tone: 'error' },
  not_executed: { label: '未执行（失败即停）', icon: '○', tone: 'info' },
  rejected: { label: '被拒绝', icon: '⊘', tone: 'error' },
  undone: { label: '已撤销', icon: '↶', tone: 'warning' },
}
