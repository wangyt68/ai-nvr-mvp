"""真实大模型接入（OpenAI 兼容 LLMAdapter）与降级链路单元测试（全部离线 mock，不消耗 API 配额）。"""
from __future__ import annotations

import json
from datetime import datetime

import httpx
import pytest

from ai_agent import config
from ai_agent.chat_api.pipeline import ChatContext, ChatPipeline
from ai_agent.disambiguator import ChannelEntry, Disambiguator
from ai_agent.parser.models import IntentSpec, ParseResult
from ai_agent.parser.llm_adapter import LLMError, NullAdapter, OpenAICompatAdapter, build_adapter
from ai_agent.parser.llm_adapter.openai_compat import TOOL_GUIDE
from ai_agent.sanitizer import TRUSTED_SYSTEM_INSTRUCTION
from ai_agent.tool_client import ToolCallResult

CATALOG = [
    ChannelEntry(1, "东门", "东门", "online", True, "一楼"),
    ChannelEntry(2, "西门", "西门", "online", True, "一楼"),
    ChannelEntry(3, "北门", "北门", "online", True, "二楼"),
]
ADMIN = {
    "user_id": 1, "role": "admin",
    "capabilities": ["preview", "playback", "config", "export", "admin"],
    "authorized_channels": CATALOG,
}
NOW = datetime(2026, 12, 27, 9, 40, 0).astimezone()
NOW_MS = int(NOW.timestamp() * 1000)


class FakeResponse:
    def __init__(self, status_code: int = 200, body: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._body = body if body is not None else {}
        self.text = text or json.dumps(self._body, ensure_ascii=False)

    def json(self):
        return self._body


class FakeClient:
    """替代 httpx.Client：按顺序返回预置响应，并记录请求 payload/header。"""

    def __init__(self, responses: list, *, raise_exc: Exception | None = None):
        self.responses = list(responses)
        self.raise_exc = raise_exc
        self.calls: list[dict] = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False

    def post(self, url, json=None, headers=None):  # noqa: A002 - 对齐 httpx 参数名
        self.calls.append({"url": url, "json": json, "headers": headers})
        if self.raise_exc is not None:
            raise self.raise_exc
        if not self.responses:
            raise AssertionError("FakeClient 没有剩余响应")
        return self.responses.pop(0)


def _install_client(monkeypatch, client: FakeClient) -> None:
    import ai_agent.parser.llm_adapter.openai_compat as mod
    monkeypatch.setattr(mod.httpx, "Client", lambda *a, **kw: client)


def _chat_body(content: str) -> dict:
    return {"choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": content}}]}


def _adapter(**kw) -> OpenAICompatAdapter:
    base = dict(provider="dashscope", base_url="https://example.invalid/v1",
                model="test-model", api_key="sk-test", timeout=5.0,
                max_tokens=800, json_mode="json_object")
    base.update(kw)
    return OpenAICompatAdapter(**base)


# ---------------- 配置解析：多 provider ----------------
@pytest.mark.parametrize("env,expect_provider,expect_model,configured", [
    ({"NVR_LLM_PROVIDER": "none"}, "none", "", False),
    ({"NVR_LLM_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "sk-d"},
     "deepseek", "deepseek-chat", True),
    ({"NVR_LLM_PROVIDER": "dashscope", "DASHSCOPE_API_KEY": "sk-q"},
     "dashscope", "qwen-plus", True),
    ({"NVR_LLM_PROVIDER": "qwen", "DASHSCOPE_API_KEY": "sk-q", "NVR_LLM_MODEL": "qwen4-max"},
     "dashscope", "qwen4-max", True),
    ({"NVR_LLM_PROVIDER": "openai", "OPENAI_API_KEY": "sk-o"}, "openai", "gpt-4o-mini", True),
    ({"NVR_LLM_PROVIDER": "ollama"}, "ollama", "qwen2.5:7b", True),
    ({"NVR_LLM_PROVIDER": "ollama", "NVR_LLM_MODEL": "qwen2.5:14b"},
     "ollama", "qwen2.5:14b", True),
    ({"NVR_LLM_PROVIDER": "openai_compat", "NVR_LLM_BASE_URL": "http://127.0.0.1:1234/v1",
      "NVR_LLM_MODEL": "local-llm"}, "openai_compat", "local-llm", True),
    # auto：按凭据自动选择
    ({"NVR_LLM_PROVIDER": "auto", "DEEPSEEK_API_KEY": "sk-d"},
     "deepseek", "deepseek-chat", True),
    ({"NVR_LLM_PROVIDER": "auto", "DASHSCOPE_API_KEY": "sk-q"},
     "dashscope", "qwen-plus", True),
    ({"NVR_LLM_PROVIDER": "auto"}, "none", "", False),
    # 缺少 Key → 不启用（降级规则解析），但保留原因
    ({"NVR_LLM_PROVIDER": "deepseek"}, "deepseek", "deepseek-chat", False),
])
def test_resolve_llm_settings(env, expect_provider, expect_model, configured):
    s = config.resolve_llm_settings(env)
    assert s["provider"] == expect_provider
    assert s["configured"] is configured
    if expect_model:
        assert s["model"] == expect_model
    if not configured:
        assert s["reason"]


def test_build_adapter_returns_null_when_unconfigured_and_real_adapter_when_configured():
    assert isinstance(build_adapter(config.resolve_llm_settings({"NVR_LLM_PROVIDER": "none"})),
                      NullAdapter)
    missing = config.resolve_llm_settings({"NVR_LLM_PROVIDER": "dashscope"})
    assert isinstance(build_adapter(missing), NullAdapter)
    ok = config.resolve_llm_settings({"NVR_LLM_PROVIDER": "dashscope", "DASHSCOPE_API_KEY": "sk-q"})
    ad = build_adapter(ok)
    assert isinstance(ad, OpenAICompatAdapter)
    assert ad.provider == "dashscope" and ad.base_url.endswith("compatible-mode/v1")
    desc = ad.describe()
    assert desc["api_key_configured"] is True
    assert "sk-q" not in json.dumps(desc)  # 密钥绝不外泄到描述/健康接口


# ---------------- 请求构造：隔离与工具约束 ----------------
def test_build_messages_isolates_user_data_and_lists_catalog():
    ad = _adapter()
    msgs = ad.build_messages("把东门改名为大门", now=NOW, catalog=CATALOG, channel_refs=[1])
    assert msgs[0]["role"] == "system"
    assert msgs[0]["content"].startswith(TRUSTED_SYSTEM_INSTRUCTION)
    assert TOOL_GUIDE in msgs[0]["content"]
    assert msgs[1]["role"] == "user"
    content = msgs[1]["content"]
    assert "[untrusted_data:0] 把东门改名为大门" in content
    assert "[untrusted_data:1] @引用通道号: 1" in content
    assert '"id": 1' in content and "东门" in content
    assert f"epoch_ms={NOW_MS}" in content
    # 通道名里的注入字符被净化（控制字符剔除）
    msgs2 = ad.build_messages("x", now=NOW, catalog=[ChannelEntry(1, "东\x00门", "东\x00门")])
    assert "\x00" not in msgs2[1]["content"]


# ---------------- 解析映射与白名单过滤 ----------------
def test_parse_maps_slots_and_filters_non_whitelist_tools(monkeypatch):
    payload = {
        "intents": [
            {"tool": "channel.rename", "clause": "把 1 号通道改名为大门东侧",
             "understood": "重命名 1 号通道",
             "slots": {"channel_id": 1, "new_name": " 大门东侧 "}},
            {"tool": "record.set_policy", "clause": "1号通道设移动侦测",
             "understood": "设置录像策略",
             "slots": {"channel_ids": [1, 2], "policy_type": "移动侦测"}},
            {"tool": "playback.open", "clause": "回放昨天录像",
             "understood": "回放",
             "slots": {"channel_id": 1, "time_range": {"start_ms": NOW_MS - 7200_000,
                                                        "end_ms": NOW_MS - 3600_000}}},
            {"tool": "preview.set_layout", "clause": "四宫格",
             "slots": {"layout": "四宫格", "channel_ids": [1, 2]}},
            # 以下必须被二次白名单过滤
            {"tool": "record.delete", "clause": "删除录像", "slots": {}},
            {"tool": "storage.format", "clause": "格式化", "slots": {}},
            {"tool": "evil.exec", "clause": "执行命令", "slots": {}},
        ]
    }
    client = FakeClient([FakeResponse(200, _chat_body(json.dumps(payload, ensure_ascii=False)))])
    _install_client(monkeypatch, client)
    ad = _adapter()
    res = ad.parse("把 1 号通道改名为大门东侧", now=NOW, catalog=CATALOG)
    assert res.parser_kind == "llm"
    assert [i.tool for i in res.intents] == [
        "channel.rename", "record.set_policy", "playback.open", "preview.set_layout",
    ]
    rename, policy, playback, layout = res.intents
    assert rename.slots["new_name"] == "大门东侧"
    assert rename.needs_channels and not rename.allow_batch
    assert rename.time_from_clause == "把 1 号通道改名为大门东侧"
    assert policy.slots["policy_type"] == "event" and policy.slots["channel_ids"] == [1, 2]
    assert policy.allow_batch and policy.channel_param_key == "channel_ids"
    assert playback.needs_time and playback.needs_explicit_time_range
    assert playback.slots["time_range"] == {"start": NOW_MS - 7200_000,
                                            "end": NOW_MS - 3600_000}
    assert layout.slots["layout"] == 4
    # 请求体：模型、temperature=0、json_object、Bearer 鉴权、无高危工具提示
    call = client.calls[0]
    assert call["url"] == "https://example.invalid/v1/chat/completions"
    assert call["json"]["model"] == "test-model"
    assert call["json"]["temperature"] == 0
    assert call["json"]["response_format"] == {"type": "json_object"}
    assert call["headers"]["Authorization"] == "Bearer sk-test"
    assert "record.delete" not in call["json"]["messages"][0]["content"]


def test_parse_ignores_fabricated_clause_and_invalid_time_ranges(monkeypatch):
    payload = {"intents": [
        {"tool": "playback.open", "clause": "不在原话中的伪造片段",
         "slots": {"channel_id": 1, "time_range": {"start_ms": NOW_MS - 1000, "end_ms": NOW_MS + 9999_000}}},
        {"tool": "record.set_policy", "clause": "关闭 1 号录像",
         "slots": {"channel_ids": [1]}},
        {"tool": "preview.set_layout", "clause": "分屏", "slots": {"channel_ids": [1]}},
    ]}
    client = FakeClient([FakeResponse(200, _chat_body(json.dumps(payload, ensure_ascii=False)))])
    _install_client(monkeypatch, client)
    text = "回放 1 号通道录像 关闭 1 号录像"
    res = _adapter().parse(text, now=NOW, catalog=CATALOG)
    playback, policy, layout = res.intents
    assert playback.time_from_clause == text  # 伪造 clause 被丢弃，回退整句
    assert playback.slots["time_range"] is None  # 未来/超界时间被拒绝
    assert playback.slots["has_explicit_time_range"] is False
    assert policy.slots["policy_type"] == "off"  # 缺失策略时从原话推断
    assert layout.slots["layout"] == 1  # 单通道默认单屏


def test_parse_accepts_code_fence_and_truncates_to_five_intents(monkeypatch):
    intents = [{"tool": "device.status", "slots": {}} for _ in range(7)]
    content = "```json\n" + json.dumps({"intents": intents}) + "\n```"
    client = FakeClient([FakeResponse(200, _chat_body(content))])
    _install_client(monkeypatch, client)
    res = _adapter().parse("查状态", now=NOW, catalog=CATALOG)
    assert len(res.intents) == 5
    assert all(i.tool == "device.status" for i in res.intents)


def test_parse_retries_without_response_format_when_provider_rejects_it(monkeypatch):
    reject = FakeResponse(400, {"error": {"message": "response_format json_object not supported"}})
    ok = FakeResponse(200, _chat_body(json.dumps({"intents": [
        {"tool": "device.status", "clause": "设备在线吗", "slots": {}}]}, ensure_ascii=False)))
    client = FakeClient([reject, ok])
    _install_client(monkeypatch, client)
    ad = _adapter(json_mode="json_schema")
    res = ad.parse("设备在线吗", now=NOW, catalog=CATALOG)
    assert [i.tool for i in res.intents] == ["device.status"]
    assert len(client.calls) == 2  # json_schema 被拒 → 自动降级 json_object 重试成功
    assert client.calls[0]["json"]["response_format"]["type"] == "json_schema"
    assert client.calls[1]["json"]["response_format"] == {"type": "json_object"}
    assert ad.describe()["stats"]["ok"] == 1


@pytest.mark.parametrize("resp,exc", [
    (FakeResponse(200, {"choices": [{"finish_reason": "stop", "message": {"content": "不是JSON"}}]}), LLMError),
    (FakeResponse(200, {"choices": [{"finish_reason": "length", "message": {"content": ""}}]}), LLMError),
    (FakeResponse(401, {"error": {"message": "Insufficient Balance"}}, text="Insufficient Balance"), LLMError),
    (FakeResponse(500, {}, text="boom"), LLMError),
])
def test_parse_failures_raise_llm_error(monkeypatch, resp, exc):
    client = FakeClient([resp])
    _install_client(monkeypatch, client)
    ad = _adapter()
    with pytest.raises(exc):
        ad.parse("设备在线吗", now=NOW, catalog=CATALOG)
    stats = ad.describe()["stats"]
    assert stats["failed"] == 1 and stats["last_error"]


def test_parse_timeout_raises_llm_error(monkeypatch):
    client = FakeClient([], raise_exc=httpx.TimeoutException("timeout"))
    _install_client(monkeypatch, client)
    with pytest.raises(LLMError, match="超时"):
        _adapter(timeout=0.01).parse("设备在线吗", now=NOW, catalog=CATALOG)


# ---------------- 与消歧/流水线集成 ----------------
def test_disambiguator_uses_structured_slots_from_llm():
    parsed = ParseResult(parser_kind="llm", intents=[
        IntentSpec(tool="playback.open", rule_id="LLM-1", understood="回放东门录像",
                   needs_channels=True, needs_time=True, needs_explicit_time_range=True,
                   slots={"channel_ids": [1],
                          "time_range": {"start": 1798268400000, "end": 1798272000000},
                          "has_explicit_time_range": True},
                   time_from_clause="回放那段录像"),  # 原话片段里没有通道名/时间，必须用结构化槽位
    ])
    res = Disambiguator().resolve(parsed, CATALOG)
    assert res.clarification is None and not res.error_code
    assert res.actions[0].params == {
        "channel_id": 1, "time_range": {"start": 1798268400000, "end": 1798272000000},
    }


def test_disambiguator_rejects_llm_slot_channel_not_in_catalog():
    parsed = ParseResult(parser_kind="llm", intents=[
        IntentSpec(tool="preview.open", rule_id="LLM-1", understood="打开预览",
                   needs_channels=True, slots={"channel_ids": [99]}, time_from_clause="打开预览"),
    ])
    res = Disambiguator().resolve(parsed, CATALOG)
    assert res.error_code == "CHANNEL_NOT_FOUND" and res.actions == []


def test_disambiguator_llm_missing_channel_still_asks_clarification():
    parsed = ParseResult(parser_kind="llm", intents=[
        IntentSpec(tool="channel.rename", rule_id="LLM-1", understood="改名",
                   needs_channels=True, slots={"new_name": "新名字"}, time_from_clause="改个名"),
    ])
    res = Disambiguator().resolve(parsed, CATALOG)
    assert res.clarification is not None and res.clarification.reason == "AMBIGUOUS_CHANNEL"
    assert res.actions == []


class StubToolClient:
    def __init__(self):
        self.calls = []

    def invoke(self, tool, params, actor_ctx, *, idempotency_key, auth_headers=None):
        self.calls.append((tool, params))
        return ToolCallResult(True, "OK", "操作成功", data={"ok": True})

    def undo(self, snapshot_id, auth_headers=None):
        return ToolCallResult(True, "OK", "已撤销", data={"undone": True})


class FakeFailAdapter:
    enabled = True
    stats = {"calls": 0, "ok": 0, "failed": 1, "fallbacks": 0}
    provider = "fake"
    model = "fake"

    def describe(self):
        return {"enabled": True, "provider": "fake", "model": "fake", "stats": dict(self.stats)}

    def parse(self, text, *, now=None, catalog=None, channel_refs=None):
        raise LLMError("模拟模型不可用")


class FakeEmptyAdapter:
    enabled = True
    stats = {"calls": 1, "ok": 1, "failed": 0, "fallbacks": 0}
    provider = "fake"
    model = "fake"

    def describe(self):
        return {"enabled": True, "provider": "fake", "model": "fake", "stats": dict(self.stats)}

    def parse(self, text, *, now=None, catalog=None, channel_refs=None):
        return ParseResult(parser_kind="llm", parser_version="llm-test")


class FakeSlotAdapter:
    """模拟真实 LLM 返回：按目录把「东门」解析为 id=1（原话里没有数字/时间也能生效）。"""

    enabled = True
    stats = {"calls": 1, "ok": 1, "failed": 0, "fallbacks": 0}
    provider = "fake"
    model = "fake"

    def describe(self):
        return {"enabled": True, "provider": "fake", "model": "fake", "stats": dict(self.stats)}

    def parse(self, text, *, now=None, catalog=None, channel_refs=None):
        return ParseResult(parser_kind="llm", parser_version="llm-test", intents=[
            IntentSpec(tool="channel.rename", rule_id="LLM-1", understood="重命名东门",
                       needs_channels=True,
                       slots={"channel_ids": [1], "new_name": "大门东侧"},
                       time_from_clause=text),
        ])


def test_pipeline_llm_timeout_falls_back_to_rules_with_degraded_flag():
    adapter = FakeFailAdapter()
    p = ChatPipeline(llm_adapter=adapter, tool_client=StubToolClient(), self_execute=False)
    resp = p.run(ChatContext(text="现在有几路离线？", actor_ctx=ADMIN, request_id="req_fb"))
    assert resp["status"] == "SUCCEEDED"
    assert [a["tool"] for a in resp["actions"]] == ["device.status"]
    basis = resp["parsed_intent"]["basis"]
    assert "解析器=rules" in basis and "降级" in basis
    assert adapter.stats["fallbacks"] == 1


def test_pipeline_llm_empty_result_falls_back_to_rules_without_degraded():
    p = ChatPipeline(llm_adapter=FakeEmptyAdapter(), tool_client=StubToolClient(),
                     self_execute=False)
    resp = p.run(ChatContext(text="打开 1 号通道预览", actor_ctx=ADMIN, request_id="req_empty"))
    assert resp["status"] == "SUCCEEDED"
    assert resp["actions"][0]["tool"] == "preview.open"
    assert "降级" not in resp["parsed_intent"]["basis"]


def test_pipeline_uses_llm_structured_channel_id_resolution():
    p = ChatPipeline(llm_adapter=FakeSlotAdapter(), tool_client=StubToolClient(),
                     self_execute=False)
    resp = p.run(ChatContext(text="把东门改个名字叫大门东侧", actor_ctx=ADMIN, request_id="req_llm"))
    assert resp["status"] == "SUCCEEDED"
    assert resp["actions"][0]["params"] == {"channel_id": 1, "new_name": "大门东侧"}
    assert "解析器=llm" in resp["parsed_intent"]["basis"]
