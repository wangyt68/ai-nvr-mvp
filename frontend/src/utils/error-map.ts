/** 错误码 → E-01~E-14 与 UI 文案/语义映射（对齐 MVP-02 §8.2、MVP-01B §7.5、后端 shared/error_codes.py） */

export type NoticeTone = 'error' | 'warning' | 'info' | 'success'

export interface ErrorPresentation {
  eRef: string
  title: string
  tone: NoticeTone
  recovery?: string
  action?: 'example' | 'channels' | 'retry' | 'storage' | 'login' | 'none'
}

export const ERROR_PRESENTATION: Record<string, ErrorPresentation> = {
  PARSE_FAILED: {
    eRef: 'E-01',
    title: '没太理解这条指令，可以说：『把 1 号通道改名』『现在有几路离线』',
    tone: 'info',
    recovery: '改写指令或点选下方示例指令',
    action: 'example',
  },
  AMBIGUOUS_CHANNEL: {
    eRef: 'E-02',
    title: '找到多个匹配通道，请指明要操作哪一路',
    tone: 'info',
    recovery: '在候选卡片中点选具体通道（不会默认选中）',
  },
  CHANNEL_NOT_FOUND: {
    eRef: 'E-03',
    title: '未找到指定通道，请核对通道编号或名称',
    tone: 'error',
    recovery: '查看通道列表后重新输入',
    action: 'channels',
  },
  AMBIGUOUS_TIME: {
    eRef: 'E-04',
    title: '请补充具体回放时间，例如：昨天 15:00 到 16:00',
    tone: 'info',
    recovery: '补全起止时间后重新发送',
  },
  CHANNEL_OFFLINE: {
    eRef: 'E-05',
    title: '目标通道当前离线，无法预览/配置，请检查设备连接',
    tone: 'warning',
    recovery: '检查设备连接后重试，其他通道不受影响',
    action: 'retry',
  },
  FORBIDDEN: {
    eRef: 'E-06',
    title: '当前账号无此操作权限，请联系管理员',
    tone: 'error',
    recovery: '不提供越权入口，如需操作请联系管理员授权',
  },
  HIGH_RISK_BLOCKED: {
    eRef: 'E-07',
    title: '该操作影响范围较大，已取消，未做任何更改',
    tone: 'warning',
    recovery: '如需执行，请重新发起完整二次确认',
  },
  PROMPT_INJECTION_BLOCKED: {
    eRef: 'E-08',
    title: '检测到不可执行的指令内容，已忽略，仅按原意处理',
    tone: 'warning',
    recovery: '相关内容仅作为纯数据展示，不触发动作',
  },
  AI_UNAVAILABLE: {
    eRef: 'E-09',
    title: 'AI 助手正在恢复，录像与预览正常，您可继续使用传统界面',
    tone: 'warning',
    recovery: 'AI 服务自动重启恢复后将自动解禁发送',
  },
  PARTIAL_FAILURE: {
    eRef: 'E-10',
    title: '批量操作部分失败，已停止，可重试或跳过继续',
    tone: 'error',
    recovery: '查看逐条回执中的具体原因，重试失败项或跳过继续',
    action: 'retry',
  },
  STORAGE_FULL: {
    eRef: 'E-11',
    title: '磁盘空间不足，可能影响录像，请清理或更换硬盘',
    tone: 'error',
    recovery: '查看存储状态，清理或更换硬盘',
    action: 'storage',
  },
  INVALID_PARAM: {
    eRef: 'E-12',
    title: '参数不合法：请检查输入范围后重新输入',
    tone: 'error',
    recovery: '按提示修正时间区间 / 枚举 / 名称长度',
  },
  SESSION_EXPIRED: {
    eRef: 'E-13',
    title: '登录已超时，请重新登录后继续',
    tone: 'warning',
    recovery: '重新登录后对话草稿将自动回填',
    action: 'login',
  },
  UNAUTHORIZED: {
    eRef: 'E-13',
    title: '请先登录',
    tone: 'warning',
    recovery: '登录后继续操作',
    action: 'login',
  },
  UNDO_UNAVAILABLE: {
    eRef: 'E-14',
    title: '该操作已无法自动撤销，请在传统界面手动调整',
    tone: 'warning',
    recovery: '无快照 / 被覆盖 / 超出保留期',
  },
  TOOL_NOT_ALLOWED: {
    eRef: 'E-01',
    title: '此操作不在 AI 可执行范围内',
    tone: 'warning',
    recovery: '试试查询状态、预览回放或改名与录像策略',
    action: 'example',
  },
  CONFIRM_REQUIRED: {
    eRef: 'FR-15',
    title: '该操作影响多个通道，请确认动作清单后执行',
    tone: 'warning',
  },
  DRY_RUN_REQUIRED: {
    eRef: 'FR-16',
    title: '高危操作需先查看影响范围并二次确认',
    tone: 'error',
  },
  TOOL_TIMEOUT: {
    eRef: '-',
    title: '设备响应超时，请检查连接后重试',
    tone: 'error',
    recovery: '检查设备网络后重试',
    action: 'retry',
  },
  INTERNAL_ERROR: {
    eRef: '-',
    title: '操作未完成，请查看日志或联系管理员',
    tone: 'error',
    recovery: '不暴露堆栈或敏感信息',
  },
  WEAK_PASSWORD: {
    eRef: '-',
    title: '密码需至少 8 位且包含大小写字母与数字',
    tone: 'error',
  },
  PASSWORD_REUSE: {
    eRef: '-',
    title: '新密码不能与最近 3 次密码相同',
    tone: 'error',
  },
  ACCOUNT_LOCKED: {
    eRef: '-',
    title: '密码错误次数过多，账号已临时锁定，请稍后再试',
    tone: 'error',
  },
}

/** 获取错误展示信息；优先使用后端 message（已按 §8.2 映射，禁止「系统繁忙」覆盖） */
export function presentationFor(code: string, backendMessage?: string): ErrorPresentation {
  const known = ERROR_PRESENTATION[code]
  if (known) {
    return backendMessage && backendMessage !== known.title
      ? { ...known, title: backendMessage }
      : known
  }
  return {
    eRef: '-',
    title: backendMessage || '操作未完成，请查看日志或联系管理员',
    tone: 'error',
  }
}

/** 审计提示：拒绝/拦截/取消响应带 audited=true 时呈现「已记入审计」 */
export function auditText(audited?: boolean | null): string {
  return audited ? '已记入审计' : ''
}
