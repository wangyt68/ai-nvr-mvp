"""模型用量累计与延迟分位统计（离线 mock）。"""
from __future__ import annotations

import json

from ai_agent.parser.llm_adapter import OpenAICompatAdapter

FACTS = {
    "kind": "action_result", "status": "SUCCEEDED", "code": "OK",
    "executed_count": 1, "total_count": 1, "channel_ids": [1], "channel_count": 1,
    "undo_available": True,
    "actions": [{
        "index": 1, "tool": "channel.rename", "tool_label": "重命名通道",
        "params_display": {"channel": "东门", "new_name": "北门"},
        "result": "success", "message": "",
    }],
}


class _Resp:
    status_code = 200

    def __init__(self, content: str):
        self._body = {
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 18, "total_tokens": 138},
        }
        self.text = json.dumps(self._body, ensure_ascii=False)

    def json(self):
        return self._body


class _Client:
    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, json=None, headers=None):
        return _Resp("已把「东门」改名为「北门」，操作已记入审计，可以随时撤销。")


def test_usage_accumulates_and_p95_exposed(monkeypatch):
    import ai_agent.parser.llm_adapter.openai_compat as mod

    monkeypatch.setattr(mod.httpx, "Client", _Client)
    adapter = OpenAICompatAdapter(provider="dashscope", base_url="https://example.invalid/v1",
                                  model="test-model", api_key="sk-test", timeout=20.0,
                                  max_tokens=1500, json_mode="json_object")
    text = adapter.summarize(FACTS)
    assert "北门" in text
    desc = adapter.describe()
    assert desc["usage"] == {"calls": 1, "prompt_tokens": 120,
                             "completion_tokens": 18, "total_tokens": 138}
    assert set(desc["latency_p95_ms"]) == {"intent", "qa", "summary", "query", "insight"}
    assert isinstance(desc["latency_p95_ms"]["summary"], int)
    assert desc["latency_p95_ms"]["intent"] == 0

    # 第二次调用累计
    adapter.summarize(FACTS)
    d2 = adapter.describe()
    assert d2["usage"]["calls"] == 2 and d2["usage"]["total_tokens"] == 276
