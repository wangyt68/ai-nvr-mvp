"""统一错误码与面向用户的提示文案（对齐 MVP-02 §8.2 / MVP-01 §6.2 E-01~E-14）。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ErrorDef:
    code: str
    http_status: int
    e_ref: str
    message: str


ERRORS: dict[str, ErrorDef] = {
    "OK": ErrorDef("OK", 200, "-", "操作成功"),
    "PARSE_FAILED": ErrorDef(
        "PARSE_FAILED", 400, "E-01",
        "没太理解这条指令，可以说：『把 1 号通道改名』『现在有几路离线』",
    ),
    "AMBIGUOUS_CHANNEL": ErrorDef(
        "AMBIGUOUS_CHANNEL", 409, "E-02",
        "找到多个匹配通道，请指明要操作哪一路",
    ),
    "CHANNEL_NOT_FOUND": ErrorDef(
        "CHANNEL_NOT_FOUND", 404, "E-03",
        "未找到指定通道，请核对通道编号或名称",
    ),
    "AMBIGUOUS_TIME": ErrorDef(
        "AMBIGUOUS_TIME", 409, "E-04",
        "请补充具体回放时间，例如：昨天 15:00 到 16:00",
    ),
    "CHANNEL_OFFLINE": ErrorDef(
        "CHANNEL_OFFLINE", 409, "E-05",
        "目标通道当前离线，无法预览/配置，请检查设备连接",
    ),
    "FORBIDDEN": ErrorDef(
        "FORBIDDEN", 403, "E-06",
        "当前账号无此操作权限，请联系管理员",
    ),
    "HIGH_RISK_BLOCKED": ErrorDef(
        "HIGH_RISK_BLOCKED", 403, "E-07",
        "该操作影响范围较大，已取消，未做任何更改",
    ),
    "PROMPT_INJECTION_BLOCKED": ErrorDef(
        "PROMPT_INJECTION_BLOCKED", 400, "E-08",
        "检测到不可执行的指令内容，已忽略，仅按原意处理",
    ),
    "AI_UNAVAILABLE": ErrorDef(
        "AI_UNAVAILABLE", 503, "E-09",
        "AI 助手正在恢复，录像与预览正常，您可继续使用传统界面",
    ),
    "PARTIAL_FAILURE": ErrorDef(
        "PARTIAL_FAILURE", 207, "E-10",
        "批量操作部分失败，已停止，可重试或跳过继续",
    ),
    "STORAGE_FULL": ErrorDef(
        "STORAGE_FULL", 507, "E-11",
        "磁盘空间不足，可能影响录像，请清理或更换硬盘",
    ),
    "INVALID_PARAM": ErrorDef(
        "INVALID_PARAM", 400, "E-12",
        "参数不合法：请检查输入范围后重新输入",
    ),
    "SESSION_EXPIRED": ErrorDef(
        "SESSION_EXPIRED", 401, "E-13",
        "登录已超时，请重新登录后继续",
    ),
    "UNDO_UNAVAILABLE": ErrorDef(
        "UNDO_UNAVAILABLE", 409, "E-14",
        "该操作已无法自动撤销，请在传统界面手动调整",
    ),
    "TOOL_NOT_ALLOWED": ErrorDef(
        "TOOL_NOT_ALLOWED", 403, "-",
        "此操作不在 AI 可执行范围内",
    ),
    "CONFIRM_REQUIRED": ErrorDef(
        "CONFIRM_REQUIRED", 409, "FR-15",
        "该操作影响多个通道，请确认动作清单后执行",
    ),
    "DRY_RUN_REQUIRED": ErrorDef(
        "DRY_RUN_REQUIRED", 409, "FR-16",
        "高危操作需先查看影响范围并二次确认",
    ),
    "TOOL_TIMEOUT": ErrorDef(
        "TOOL_TIMEOUT", 504, "-",
        "设备响应超时，请检查连接后重试",
    ),
    "INTERNAL_ERROR": ErrorDef(
        "INTERNAL_ERROR", 500, "-",
        "操作未完成，请查看日志或联系管理员",
    ),
    "UNAUTHORIZED": ErrorDef(
        "UNAUTHORIZED", 401, "E-13",
        "请先登录",
    ),
    "WEAK_PASSWORD": ErrorDef(
        "WEAK_PASSWORD", 400, "-",
        "密码需至少 8 位且包含大小写字母与数字",
    ),
    "PASSWORD_REUSE": ErrorDef(
        "PASSWORD_REUSE", 400, "-",
        "新密码不能与最近 3 次密码相同",
    ),
    "ACCOUNT_LOCKED": ErrorDef(
        "ACCOUNT_LOCKED", 423, "-",
        "密码错误次数过多，账号已临时锁定，请稍后再试",
    ),
}


def get_error(code: str) -> ErrorDef:
    return ERRORS.get(code, ERRORS["INTERNAL_ERROR"])


def message_for(code: str, override: str | None = None) -> str:
    if override:
        return override
    return get_error(code).message


def http_status_for(code: str) -> int:
    return get_error(code).http_status
