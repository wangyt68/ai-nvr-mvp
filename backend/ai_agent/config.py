"""ai_agent 进程配置（环境变量可覆盖；数值为目标/估算）。"""
from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger("ai_agent.config")

BACKEND_DIR = Path(__file__).resolve().parents[1]

# nvr_api 地址（tool_client 唯一出口）
NVR_API_URL = os.environ.get("NVR_API_URL", "http://127.0.0.1:8000").rstrip("/")

# 单次工具调用超时（秒，目标 5s）
TOOL_TIMEOUT_SEC = float(os.environ.get("NVR_TOOL_TIMEOUT_SEC", "5.0"))

# 执行归属：
#   0（默认）= nvr_api.tool_gateway 执行（权威审计/幂等/快照/二次确认）；ai_agent 只返回决策
#   1        = ai_agent 经 tool_client 自己执行（独立联调/无 nvr_api 场景）
SELF_EXECUTE = os.environ.get("NVR_AI_SELF_EXECUTE", "0").strip().lower() in ("1", "true", "yes")

# ---------- 大模型接入（OpenAI 兼容 /v1/chat/completions） ----------
# NVR_LLM_PROVIDER:
#   none/rules      纯规则解析（默认，不联网、不依赖模型）
#   auto            按已配置的 API Key 自动选择：NVR_LLM_BASE_URL→deepseek→dashscope→openai→ollama
#   deepseek        深度求索（https://api.deepseek.com/v1，DEEPSEEK_API_KEY）
#   dashscope/qwen  阿里云百炼通义千问兼容端点（DASHSCOPE_API_KEY）
#   openai          OpenAI 官方（OPENAI_API_KEY）
#   ollama          本机 Ollama（http://127.0.0.1:11434/v1，无需 Key）
#   openai_compat   任意 OpenAI 兼容端点（NVR_LLM_BASE_URL，可选 NVR_LLM_API_KEY）
# 显式覆盖：NVR_LLM_BASE_URL / NVR_LLM_MODEL / NVR_LLM_API_KEY / NVR_LLM_TIMEOUT_SEC /
#           NVR_LLM_MAX_TOKENS / NVR_LLM_JSON_MODE(json_object|json_schema|none)
LLM_PROVIDER_ALIASES = {
    "qwen": "dashscope", "tongyi": "dashscope", "dashscope": "dashscope",
    "deepseek": "deepseek", "openai": "openai", "ollama": "ollama", "local": "ollama",
    "openai_compat": "openai_compat", "compat": "openai_compat",
}
LLM_PROVIDER_PRESETS: dict[str, dict[str, object]] = {
    "deepseek": {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat",
                 "key_env": "DEEPSEEK_API_KEY", "requires_key": True},
    "dashscope": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                  "model": "qwen-plus", "key_env": "DASHSCOPE_API_KEY", "requires_key": True},
    "openai": {"base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini",
               "key_env": "OPENAI_API_KEY", "requires_key": True},
    "ollama": {"base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b",
               "key_env": "", "requires_key": False},
    "openai_compat": {"base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b",
                      "key_env": "", "requires_key": False},
}


def _env_float(e: dict[str, str], key: str, default: float) -> float:
    try:
        return float(e.get(key) or default)
    except (TypeError, ValueError):
        return default


def _env_int(e: dict[str, str], key: str, default: int) -> int:
    try:
        return int(e.get(key) or default)
    except (TypeError, ValueError):
        return default


def resolve_llm_settings(env: dict[str, str] | None = None) -> dict[str, object]:
    """解析 LLM 配置（每次调用读取环境变量，便于运行期/测试覆盖）。绝不记录或返回密钥明文给调用方接口。"""
    e: dict[str, str] = dict(os.environ if env is None else env)
    requested = (e.get("NVR_LLM_PROVIDER") or "none").strip().lower()
    base = {"requested_provider": requested or "none", "configured": False, "reason": "",
            "provider": "none", "base_url": "", "model": "", "api_key": "",
            "timeout_sec": _env_float(e, "NVR_LLM_TIMEOUT_SEC", 20.0),
            "max_tokens": _env_int(e, "NVR_LLM_MAX_TOKENS", 1500),
            "json_mode": (e.get("NVR_LLM_JSON_MODE") or "json_object").strip().lower()}
    if requested in ("", "none", "rules", "off"):
        base["reason"] = "NVR_LLM_PROVIDER=none（未启用大模型）"
        return base
    if requested == "auto":
        if e.get("NVR_LLM_BASE_URL") and e.get("NVR_LLM_API_KEY"):
            requested = "openai_compat"
        elif e.get("DEEPSEEK_API_KEY"):
            requested = "deepseek"
        elif e.get("DASHSCOPE_API_KEY"):
            requested = "dashscope"
        elif e.get("OPENAI_API_KEY"):
            requested = "openai"
        elif e.get("NVR_LLM_BASE_URL"):
            requested = "openai_compat"
        else:
            base["reason"] = "auto 未检测到可用的大模型凭据/端点"
            return base
    provider = LLM_PROVIDER_ALIASES.get(requested)
    if provider is None:
        base["reason"] = f"未知的 NVR_LLM_PROVIDER: {requested}"
        return base
    preset = LLM_PROVIDER_PRESETS[provider]
    api_key = e.get("NVR_LLM_API_KEY") or ""
    if not api_key:
        key_env = str(preset.get("key_env") or "")
        if key_env:
            api_key = e.get(key_env) or ""
    base.update({
        "provider": provider,
        "base_url": (e.get("NVR_LLM_BASE_URL") or str(preset["base_url"])).rstrip("/"),
        "model": e.get("NVR_LLM_MODEL") or str(preset["model"]),
        "api_key": api_key,
    })
    if preset.get("requires_key") and not api_key:
        base["reason"] = f"provider={provider} 缺少 API Key（NVR_LLM_API_KEY 或 {preset.get('key_env')}）"
        return base
    if not base["base_url"] or not base["model"]:
        base["reason"] = "缺少 NVR_LLM_BASE_URL 或 NVR_LLM_MODEL"
        return base
    base["configured"] = True
    base["reason"] = "ok"
    return base


LLM_SETTINGS = resolve_llm_settings()
# 对外展示用的有效配置（不含 API Key 明文）
LLM_PROVIDER = str(LLM_SETTINGS["provider"])
LLM_MODEL = str(LLM_SETTINGS["model"])
LLM_BASE_URL = str(LLM_SETTINGS["base_url"])
LLM_TIMEOUT_SEC = float(LLM_SETTINGS["timeout_sec"])  # type: ignore[arg-type]
LLM_MAX_TOKENS = int(LLM_SETTINGS["max_tokens"])  # type: ignore[arg-type]
LLM_JSON_MODE = str(LLM_SETTINGS["json_mode"])
# ---------- 通用 AI 问答（LLM 对话回答，仅信息与指引，不执行任何操作） ----------
# NVR_QA_ENABLED=0 关闭（退回「仅受控指令」）；仅在 LLM 已配置时生效
QA_ENABLED = (os.environ.get("NVR_QA_ENABLED", "1").strip().lower()
              not in ("0", "false", "off", "no"))
# 单次回答最大生成长度 / 返回给前端的最大字符数 / 携带的历史消息条数（不含系统与当前提问）
QA_MAX_TOKENS = int(os.environ.get("NVR_QA_MAX_TOKENS", "900") or 900)
QA_MAX_ANSWER_CHARS = int(os.environ.get("NVR_QA_MAX_ANSWER_CHARS", "2000") or 2000)
QA_HISTORY_MSGS = int(os.environ.get("NVR_QA_HISTORY_MSGS", "6") or 6)
QA_HISTORY_CHARS = int(os.environ.get("NVR_QA_HISTORY_CHARS", "600") or 600)
LLM_CONFIGURED = bool(LLM_SETTINGS["configured"])
LLM_REASON = str(LLM_SETTINGS["reason"])

# ---------- 操作结果摘要（F1：模板兜底 + 可选 LLM 改写，仅复述回执事实） ----------
# NVR_SUMMARY_ENABLED=0 关闭摘要（nvr_api 侧同时读取该开关决定是否装配）
# NVR_SUMMARY_LLM: 1/auto=有可用模型时允许第二段 LLM 改写；0/false/off=仅确定性模板
# NVR_SUMMARY_TIMEOUT_SEC 第二段超时（默认 2.5s，失败静默回退模板）
# NVR_SUMMARY_MAX_TOKENS 最大生成 token / NVR_SUMMARY_MAX_CHARS 摘要最大字符数（默认 160）
def resolve_summary_settings(env: dict[str, str] | None = None) -> dict[str, object]:
    """每次调用读取环境变量，便于运行期/测试覆盖（不缓存，不返回密钥）。"""
    e: dict[str, str] = dict(os.environ if env is None else env)
    enabled = (e.get("NVR_SUMMARY_ENABLED", "1") or "1").strip().lower() not in ("0", "false", "off", "no")
    llm_raw = (e.get("NVR_SUMMARY_LLM", "auto") or "auto").strip().lower()
    llm_allowed = llm_raw not in ("0", "false", "off", "no")
    return {
        "enabled": enabled,
        "llm_allowed": enabled and llm_allowed,
        "timeout_sec": max(0.5, _env_float(e, "NVR_SUMMARY_TIMEOUT_SEC", 2.5)),
        "max_tokens": max(40, min(_env_int(e, "NVR_SUMMARY_MAX_TOKENS", 160), 600)),
        "max_chars": max(40, min(_env_int(e, "NVR_SUMMARY_MAX_CHARS", 160), 400)),
    }


SUMMARY_ENABLED = bool(resolve_summary_settings()["enabled"])
SUMMARY_TIMEOUT_SEC = float(resolve_summary_settings()["timeout_sec"])  # type: ignore[arg-type]
SUMMARY_MAX_TOKENS = int(resolve_summary_settings()["max_tokens"])  # type: ignore[arg-type]
SUMMARY_MAX_CHARS = int(resolve_summary_settings()["max_chars"])  # type: ignore[arg-type]

HOST = os.environ.get("NVR_AI_HOST", "127.0.0.1")
PORT = int(os.environ.get("NVR_AI_PORT", "8002"))

PARSER_VERSION = os.environ.get("NVR_PARSER_VERSION", "rules-0.1.0")
PROMPT_VERSION = os.environ.get("NVR_PROMPT_VERSION", "prompt-0.1.0")


def gateway_service_token() -> str:
    """与 nvr_api.load_service_token() 同源：NVR_GATEWAY_SERVICE_TOKEN →（仅 dev）JWT 密钥。

    仅用于 ai_agent 调 nvr_api /api/agent/tools/invoke（服务间令牌，不含角色）。
    SEC-09：空令牌不得当正常态——非 dev/test 环境缺令牌直接 fail-fast（明确报错，
    避免 tool_client 因 `if token and uid` 静默不带令牌头而表现为「AI 工具不可用」）；
    dev/test 保留回落但每次都打 warning，绝不输出令牌/密钥内容。
    """
    tok = os.environ.get("NVR_GATEWAY_SERVICE_TOKEN")
    if tok and tok.strip():
        return tok.strip()
    strict = os.environ.get("NVR_ENV", "dev").strip().lower() not in ("dev", "test")
    msg = ("NVR_GATEWAY_SERVICE_TOKEN 未配置；生产必须设置独立于 JWT 密钥的服务令牌"
           "（或配置 NVR_JWT_SECRET / NVR_JWT_SECRET_FILE 并保证两端一致）")
    if strict:
        logger.error("SEC-09 %s", msg)
        raise RuntimeError(msg)
    logger.warning("SEC-09 dev 回落：%s", msg)
    secret = os.environ.get("NVR_JWT_SECRET")
    if not secret:
        path = os.environ.get("NVR_JWT_SECRET_FILE") or str(BACKEND_DIR / ".jwt_secret")
        p = Path(path)
        if p.exists():
            secret = p.read_text(encoding="utf-8").strip()
    if not secret:
        logger.warning("SEC-09 dev 无可用服务令牌：AI 工具调用将返回 401，请配置 NVR_GATEWAY_SERVICE_TOKEN")
        return ""
    return secret

