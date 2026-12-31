"""stdio JSON-RPC 2.0 proxy: wrap any MCP server so writes become signed proposals."""
from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

from .gateway import Gateway, GuardError


def _reply(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


class McpGuardProxy:
    def __init__(self, gw: Gateway, command: list[str]):
        self.gw = gw
        self.proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=sys.stderr, text=True, bufsize=1,
        )
        self.pending: dict[Any, str] = {}

    def _static_risk(self, name: str) -> str:
        spec = self.gw.registry.get(name)
        if spec:
            return spec.risk
        low = name.lower()
        return ("high" if any(k in low for k in ("delete", "format", "drop", "reset", "wipe"))
                else "medium")

    def intercept_call(self, msg: dict[str, Any]) -> dict[str, Any]:
        params = msg.get("params") or {}
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        req_id = msg.get("id")
        try:
            proposal = self.gw.propose(
                name, args, actor="ai",
                raw_utterance=f"mcp.tools/call:{name}",
                parsed_intent={"tool": name, "arguments": args},
            )
            risk = proposal["risk"]
            if risk == "high":
                hint = ("高危工具调用已拦截。须在对话外完成二次认证，不得由模型自行确认。"
                        f"提案：{proposal['proposal_id']}")
            else:
                hint = ("写操作已拦截，未执行。请人工核对前后差异，并在独立确认面执行 "
                        f"agent-guard approve {proposal['proposal_id']} --phrase '确认执行' "
                        f"&& agent-guard execute {proposal['proposal_id']}")
            text = (f"[agent-guard] {name} ({risk})\n"
                    f"变更摘要：{proposal['impact_summary']}\n"
                    f"提案ID：{proposal['proposal_id']}\n{hint}")
            return _reply(req_id, {
                "isError": True,
                "content": [{"type": "text", "text": text}],
                "structuredContent": {"guard": proposal},
            })
        except GuardError as exc:
            return _reply(req_id, {
                "isError": True,
                "content": [{"type": "text", "text": f"[agent-guard] {exc.code}: {exc.message}"}],
            })

    def enrich_response(self, resp: dict[str, Any], method: str) -> dict[str, Any]:
        if method == "tools/list" and isinstance(resp.get("result"), dict):
            tools = resp["result"].get("tools") or []
            for t in tools:
                risk = self._static_risk(str(t.get("name", "")))
                t["_agent_guard"] = {"risk": risk, "approval_required": True,
                                     "static": True}
        return resp

    def run(self) -> int:
        assert self.proc.stdin and self.proc.stdout
        for line in sys.stdin:
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                self.proc.stdin.write(line)
                self.proc.stdin.flush()
                continue
            if isinstance(msg, dict):
                method = str(msg.get("method") or "")
                if method == "tools/call" and "id" in msg:
                    sys.stdout.write(json.dumps(self.intercept_call(msg), ensure_ascii=False) + "\n")
                    sys.stdout.flush()
                    continue
                if "id" in msg:
                    self.pending[msg["id"]] = method
            self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
            if not isinstance(msg, dict) or "id" not in msg:
                continue
            out = self.proc.stdout.readline()
            if not out:
                break
            try:
                resp = json.loads(out)
                resp = self.enrich_response(resp, self.pending.pop(msg["id"], ""))
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            except json.JSONDecodeError:
                sys.stdout.write(out)
            sys.stdout.flush()
        self.proc.wait()
        return self.proc.returncode
