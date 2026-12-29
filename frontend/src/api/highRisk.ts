import { apiFetch, genIdempotencyKey } from './client'
import type { ApiResponse } from '@/types/api'
import type { DryRunImpact } from '@/types/api'

/** 5 个高危工具 GUI 受控入口（MVP-02 §8.3-C / FR-16 / M2）：不接受 AI 调用 */
export type HighRiskTool =
  | 'record.delete'
  | 'storage.format'
  | 'record.set_all_off'
  | 'system.factory_reset'
  | 'auth.change_password'

export const HIGH_RISK_TOOLS: { tool: HighRiskTool; label: string; desc: string }[] = [
  { tool: 'record.delete', label: '删除录像', desc: '按通道与时间区间删除已录像片段，不可恢复' },
  { tool: 'storage.format', label: '格式化硬盘', desc: '清空媒体存储，所有录像不可恢复' },
  { tool: 'record.set_all_off', label: '关闭全部录像', desc: '停止所有通道录像计划' },
  { tool: 'system.factory_reset', label: '恢复出厂设置', desc: '清除全部配置与通道信息' },
  { tool: 'auth.change_password', label: '强制改密', desc: '修改账号密码（首登强制改密走 /api/auth/change-password）' },
]

export const highRiskApi = {
  /** 仅计算影响清单，不产生副作用（管理员） */
  dryRun(tool: HighRiskTool, params: Record<string, unknown> = {}): Promise<ApiResponse<DryRunImpact>> {
    return apiFetch<DryRunImpact>('POST', `/api/high-risk/${tool}/dry-run`, params)
  },

  /** 管理员 + 二次确认文字「确认执行」+ dry_run_token 三要素 */
  execute(
    tool: HighRiskTool,
    payload: { confirm_text: string; dry_run_token: string },
  ): Promise<ApiResponse<unknown>> {
    return apiFetch('POST', `/api/high-risk/${tool}/execute`, payload, {
      idempotencyKey: genIdempotencyKey('high-risk-exec'),
    })
  },
}
