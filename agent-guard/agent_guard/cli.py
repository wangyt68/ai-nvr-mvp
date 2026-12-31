"""CLI: demo, local service, explicit approval/undo, chain verification and MCP proxy."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .adapters.mock import MockAdapter
from .adapters.rest import RestAdapter
from .gateway import Gateway, GuardError
from .mcp_proxy import McpGuardProxy
from .registry import Registry
from .storage import Storage


def build_gateway(args: argparse.Namespace) -> Gateway:
    guard_dir = Path(args.guard_dir or os.environ.get("AGENT_GUARD_DIR")
                     or (Path.home() / ".agent-guard"))
    tools_path = Path(args.tools or os.environ.get("AGENT_GUARD_TOOLS")
                      or (Path(__file__).resolve().parents[1] / "tools.toml"))
    storage = Storage(guard_dir)
    registry = Registry.load(tools_path)
    if args.rest_base_url:
        adapter: Any = RestAdapter(args.rest_base_url, args.rest_token)
    else:
        adapter = MockAdapter()
    oob_pin = args.oob_pin or os.environ.get("AGENT_GUARD_OOB_PIN", "")
    return Gateway(storage, registry, adapter, oob_pin=oob_pin)


def _dump(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def run_demo(args: argparse.Namespace) -> int:
    demo_dir = Path(args.guard_dir or (Path.home() / ".agent-guard" / "demo"))
    args.guard_dir = str(demo_dir)
    args.rest_base_url = None
    args.oob_pin = args.oob_pin or "DEMO-OOB-PIN"
    gw = build_gateway(args)
    utterance = "打开 demo/feature_a 这个功能"
    intent = {"tool": "feature_toggle.set", "params": {"resource": "demo/feature_a", "enabled": True}}
    p = gw.propose("feature_toggle.set", intent["params"], actor="ai",
                   raw_utterance=utterance, parsed_intent=intent)
    print("[1] 签名提案（字段级 diff，未执行）")
    print("    变更摘要：", p["impact_summary"])
    print("    提案ID：", p["proposal_id"], " 风险：", p["risk"], " 可撤销：", p["undoable"])
    token = p["human_confirm"]["confirm_token"]

    try:
        gw.approve(p["proposal_id"], token, confirm_phrase="随便点一下")
        print("[FAIL] 错误确认短语竟然通过")
        return 1
    except GuardError as exc:
        print(f"[2] 错误确认短语被拒：{exc.code}")

    ap = gw.approve(p["proposal_id"], token, confirm_phrase="确认执行")
    ex = gw.execute(p["proposal_id"])
    print(f"[3] 人确认并执行：{ap['status']} → {ex['status']}；当前态={ex['state']}")
    un = gw.undo(ex["snapshot_id"])
    print(f"[4] 按快照撤销：{un['status']}；恢复态={un['state']}")

    hp = gw.propose("file.delete", {"resource": "demo/feature_b"}, actor="ai",
                    raw_utterance="删掉 demo/feature_b", parsed_intent={"tool": "file.delete"})
    htoken = hp["human_confirm"]["confirm_token"]
    try:
        gw.approve(hp["proposal_id"], htoken, oob_pin="")
        print("[FAIL] 高危操作无带外认证竟然通过")
        return 1
    except GuardError as exc:
        print(f"[5] 高危无带外认证被拒：{exc.code}（确认词/模型输出无法放行）")
    gw.approve(hp["proposal_id"], htoken, oob_pin=args.oob_pin)
    print("[6] 带外 PIN 核验通过（PIN 不进入对话上下文、不写入审计正文）")

    v = gw.verify()
    anchors = gw.chain.load_anchors()
    print(f"[7] 哈希链与只追加外锚校验：valid={v['valid']}，"
          f"verified={v['verified_count']}，anchors={len(anchors)}，digest={v['digest'][:16]}...")
    return 0 if v["valid"] else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="agent-guard", description="Auditable write guardrail for AI agents")
    ap.add_argument("--guard-dir", help="private storage dir (default ~/.agent-guard)")
    ap.add_argument("--tools", help="declarative tools.toml path")
    ap.add_argument("--rest-base-url", help="use generic REST adapter instead of built-in mock")
    ap.add_argument("--rest-token", default="")
    ap.add_argument("--oob-pin", default="", help="out-of-band PIN for high-risk approval")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("demo", help="run the full self-contained adversarial demo")
    sub.add_parser("serve", help="run local 127.0.0.1 HTTP service")
    sub.add_parser("verify", help="verify HMAC chain and anchors")
    sub.add_parser("inspect", help="show tool schemas and audit records")

    p_propose = sub.add_parser("propose")
    p_propose.add_argument("tool")
    p_propose.add_argument("params_json")
    p_propose.add_argument("--utterance", default="")
    p_propose.add_argument("--actor", default="ai")

    p_approve = sub.add_parser("approve")
    p_approve.add_argument("proposal_id")
    p_approve.add_argument("confirm_token")
    p_approve.add_argument("--phrase", default="")
    p_approve.add_argument("--oob-pin", dest="cmd_oob_pin", default="")

    p_exec = sub.add_parser("execute")
    p_exec.add_argument("proposal_id")

    p_undo = sub.add_parser("undo")
    p_undo.add_argument("snapshot_id", nargs="?", default="")

    p_mcp = sub.add_parser("mcp", help="wrap an existing MCP stdio server")
    p_mcp.add_argument("command", nargs=argparse.REMAINDER)

    args = ap.parse_args(argv)
    try:
        if args.cmd == "demo":
            return run_demo(args)
        gw = build_gateway(args)
        if args.cmd == "serve":
            from .service import serve
            serve(gw)
            return 0
        if args.cmd == "verify":
            _dump(gw.verify())
            return 0
        if args.cmd == "inspect":
            _dump({"tools": gw.registry.schemas(), "audit": gw.storage.audit_records()})
            return 0
        if args.cmd == "propose":
            _dump(gw.propose(args.tool, json.loads(args.params_json),
                             actor=args.actor, raw_utterance=args.utterance))
            return 0
        if args.cmd == "approve":
            pin = args.cmd_oob_pin or args.oob_pin
            _dump(gw.approve(args.proposal_id, args.confirm_token,
                             confirm_phrase=args.phrase, oob_pin=pin))
            return 0
        if args.cmd == "execute":
            _dump(gw.execute(args.proposal_id))
            return 0
        if args.cmd == "undo":
            _dump(gw.undo(args.snapshot_id))
            return 0
        if args.cmd == "mcp":
            cmd = args.command
            if cmd and cmd[0] == "--":
                cmd = cmd[1:]
            if not cmd:
                print("用法: agent-guard mcp -- <mcp-server-command> [args...]", file=sys.stderr)
                return 2
            return McpGuardProxy(gw, cmd).run()
    except GuardError as exc:
        print(f"[{exc.code}] {exc.message}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
