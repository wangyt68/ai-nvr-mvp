"""9 步受控流水线（MVP-02 §2.3-B / §7.2）。

严格顺序：
  1 输入隔离/注入检测 → 2 意图槽位解析 → 3 消歧 → 4 权限预检 → 5 静态风险判定
  → 6 护栏路由 → 7 受控执行/决策下发 → 8 回执或动作清单组装 → 9 审计标记（落库在 nvr_api）

★ 执行归属（与 nvr_api 实际实现对齐）：
  - 默认 `SELF_EXECUTE=0`：ai_agent 只产出**决策**（parsed_intent / actions / clarification），
    由 nvr_api.tool_gateway 统一执行（权威审计 actor_type=ai、幂等键、撤销快照、二次确认）。
  - `SELF_EXECUTE=1`：ai_agent 经 tool_client 自行调 /api/agent/tools/invoke 执行并返回 Receipt[]，
    用于独立联调或无 nvr_api 场景（此时顶层 actions 置空，避免与 nvr_api 重复执行）。

★ 响应形态：同时满足两个读者
  - 团队契约（ApiResponse）：code/status/message/data/details/request_id/ts/audited
  - nvr_api 读取的顶层决策字段：clarification / actions / parsed_intent / rejected
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from shared.constants import (
    PARSER_VERSION, PROMPT_VERSION, RISK_ORDER, STATUS_CONFIRM_REQUIRED,
    STATUS_NEEDS_CLARIFICATION, STATUS_PARTIAL_SUCCESS, STATUS_REJECTED,
    STATUS_SUCCEEDED, STATUS_UNDONE,
)
from shared.schemas.api import ApiResponse, ParsedIntent, Receipt
from shared.schemas.tool_registry import get_tool_spec
from shared.utils import now_ms

from ai_agent import config
from ai_agent.disambiguator import (
    ChannelEntry, Disambiguator, Resolution, authorized_ids, catalog_from_list,
)
from ai_agent.guardrail_router import GuardrailRouter
from ai_agent.parser import ParseResult, RuleParser
from ai_agent.parser.llm_adapter import build_adapter
from ai_agent.sanitizer import detect_injection, isolate, sanitize_display_data
from ai_agent.tool_client import ToolClient


@dataclass
class ChatContext:
    text: str
    session_id: str = ""
    channel_refs: list[int] = field(default_factory=list)
    mode: str = "execute"
    actor_ctx: dict[str, Any] = field(default_factory=dict)
    auth_headers: dict[str, str] = field(default_factory=dict)
    request_id: str = ""
    # 最近若干轮问答消息（nvr_api 从会话记录提取；仅作为不可信上下文供通用问答使用）
    history: list[dict[str, str]] = field(default_factory=list)


def build_parsed_intent(
    resolution: Resolution,
    *,
    parser_version: str = PARSER_VERSION,
    prompt_version: str = PROMPT_VERSION,
    parser_kind: str = "rules",
    confidence: float = 0.95,
    degraded: bool = False,
) -> ParsedIntent:
    """由 Actions 结构化生成卡片 A 三段式（无自由文本替代，MVP-02 §8.6）。"""
    actions = resolution.actions
    understood = "；".join(resolution.considered_understood) or "未识别的意图"
    will_execute = "；".join(
        f"{a.tool}({a.params})" if a.tool != "__undo__" else "撤销上一步中风险操作"
        for a in actions
    )
    risk_label = max((a.risk_level for a in actions),
                     key=lambda r: RISK_ORDER.get(r, 0), default="low")
    impact = sum(a.impact_channel_count for a in actions)
    return ParsedIntent(
        understood=f"我理解你要做的是：{understood}",
        will_execute=f"将执行：{will_execute}",
        risk_label=risk_label,  # type: ignore[arg-type]
        actions=actions,
        impact_summary=f"涉及 {impact} 路通道、{len(actions)} 条动作",
        basis=(
            f"解析器={parser_kind}/{parser_version}，prompt={prompt_version}，"
            "风险等级取自 TOOL_REGISTRY 静态元数据"
            + ("（LLM 不可用已降级规则解析）" if degraded else "")
        ),
        parser_version=parser_version,
        prompt_version=prompt_version,
        confidence=confidence,
    )


# 仅在「求解释/求方法」的提问上使用（不包含通用的「吗？/呢？」结尾，以免把「改个名可以吗？」这类
# 真正的操作请求误判为问答而跳过消歧反问）。
_HOWTO_HINTS = ("怎么", "如何", "怎样", "为什么", "为啥", "是什么", "什么意思", "怎么办",
                "咋办", "咋弄", "怎么弄", "有哪些", "有哪些", "教我")


def _asks_howto(text: str) -> bool:
    """是否是「怎么做/为什么/是什么」类求解释的提问。"""
    t = (text or "").strip()
    return bool(t) and any(w in t for w in _HOWTO_HINTS)


def _has_explicit_channel_ref(parsed: ParseResult) -> bool:
    """原话里用户是否明确提到了通道（编号/名称/分组）；明确提到才按 CHANNEL_NOT_FOUND 拒绝。"""
    for intent in parsed.intents:
        slots = intent.slots or {}
        if slots.get("channel_numbers") or slots.get("channel_ids") or slots.get("group_expr"):
            return True
    return False

def _envelope(
    *, code: str, status: str, message: str, request_id: str, ts: int,
    data: Any = None, details: Any = None, audited: bool = True,
    parsed_intent: dict[str, Any] | None = None,
    actions: list[dict[str, Any]] | None = None,
    clarification: dict[str, Any] | None = None,
    rejected: bool | None = None,
    **extra: Any,
) -> dict[str, Any]:
    base = ApiResponse(
        code=code, status=status, message=message, data=data, details=details,
        request_id=request_id, ts=ts, audited=audited,
    ).model_dump()
    base["parsed_intent"] = parsed_intent
    base["actions"] = actions if actions is not None else []
    base["clarification"] = clarification
    if rejected is not None:
        base["rejected"] = rejected
    base.update(extra)
    return base


class ChatPipeline:
    def __init__(
        self,
        *,
        rule_parser: RuleParser | None = None,
        llm_adapter=None,
        disambiguator: Disambiguator | None = None,
        router: GuardrailRouter | None = None,
        tool_client: ToolClient | None = None,
        self_execute: bool | None = None,
    ):
        self.rule_parser = rule_parser or RuleParser()
        self.llm_adapter = llm_adapter if llm_adapter is not None else build_adapter()
        self.disambiguator = disambiguator or Disambiguator()
        self.router = router or GuardrailRouter()
        self.tool_client = tool_client or ToolClient()
        self.self_execute = config.SELF_EXECUTE if self_execute is None else self_execute

    # ---------- 步骤 3 辅助：通道目录 ----------
    def _catalog(self, ctx: ChatContext) -> list[ChannelEntry]:
        raw = ctx.actor_ctx.get("authorized_channels")
        # 形态 A（契约列表）：直接可构造目录
        entries = catalog_from_list(raw)
        if entries:
            return entries
        # 形态 B（nvr_api 实际：{capability: [ids]}）→ 经受控网关取通道明细
        res = self.tool_client.invoke(
            "channel.list", {}, ctx.actor_ctx,
            idempotency_key=f"{ctx.request_id}:catalog",
            auth_headers=ctx.auth_headers,
        )
        if res.success and isinstance(res.data, dict):
            entries = catalog_from_list(res.data.get("channels", []))
            if entries:
                return entries
        # 兜底：仅有授权通道号（网关不可达时仍可按编号消歧，别名匹配降级）
        ids = sorted(authorized_ids(raw))
        return [ChannelEntry(cid, f"{cid}号通道", f"{cid}号通道", "online", True) for cid in ids]

    # ---------- 步骤 2 辅助：解析（LLM 可插拔；异常自动降级规则解析） ----------
    @property
    def llm_enabled(self) -> bool:
        return bool(getattr(self.llm_adapter, "enabled", False))

    def _parse(self, text: str, *, catalog=None, channel_refs=None, now=None
               ) -> tuple[ParseResult, bool]:
        """返回 (ParseResult, degraded)。

        - 启用 LLM：先调用 LLM（携带通道目录/@引用/当前时间），成功且产出意图 → 使用；
          LLM 返回空意图/不可用/超时/非法输出 → 回退规则解析；
          若因异常回退，degraded=True（解析依据注明「LLM 不可用已降级规则解析」）。
        - 未启用 LLM（provider=none）→ 纯规则解析。
        """
        if self.llm_enabled:
            try:
                plan = self.llm_adapter.parse(
                    text, now=now, catalog=catalog, channel_refs=channel_refs,
                )
                if plan.intents:
                    return plan, False
                # LLM 没给出可用意图：交给规则解析兜底（覆盖模型漏识别/极简指令）
                rule_res = self.rule_parser.parse(text, now=now)
                if rule_res.intents:
                    return rule_res, False
                return plan, False
            except Exception:  # noqa: BLE001 - 任何 LLM 异常都不得影响可用性
                stats = getattr(self.llm_adapter, "stats", None)
                if isinstance(stats, dict):
                    stats["fallbacks"] = int(stats.get("fallbacks", 0)) + 1
                return self.rule_parser.parse(text, now=now), True
        return self.rule_parser.parse(text, now=now), False

    # ---------- 通用 AI 问答（仅信息与指引，不产生任何动作） ----------
    _QA_SNAPSHOT_KEYS = ("id", "name", "group", "status", "protocol", "ip", "recording",
                        "capacity_gb", "free_gb", "usable_record_hours", "warning")

    def _qa_available(self) -> bool:
        """通用问答可用条件：配置开启 + 真实 LLM 启用 + 适配器实现 answer()。"""
        return bool(
            getattr(config, "QA_ENABLED", True)
            and self.llm_enabled
            and callable(getattr(self.llm_adapter, "answer", None))
        )

    def _qa_snapshot(self, ctx: ChatContext) -> tuple[dict[str, Any], list[str]]:
        """经 Tool Gateway 取只读实时快照（通道/设备/存储），仅保留展示字段。"""
        snap: dict[str, Any] = {}
        used: list[str] = []
        for tool, key in (("channel.list", "channels"), ("device.status", "devices"),
                          ("storage.status", "storage")):
            try:
                res = self.tool_client.invoke(
                    tool, {}, ctx.actor_ctx,
                    idempotency_key=f"{ctx.request_id}:qa:{tool}",
                    auth_headers=ctx.auth_headers,
                )
            except Exception:  # noqa: BLE001 - 快照失败不影响问答（告知模型无实时数据）
                continue
            if not getattr(res, "success", False):
                continue
            raw_rows: Any = None
            qr = getattr(res, "query_result", None)
            if qr is not None and isinstance(getattr(qr, "rows", None), list):
                raw_rows = qr.rows
            elif isinstance(getattr(res, "data", None), dict):
                data = res.data
                if isinstance(data.get("rows"), list):
                    raw_rows = data["rows"]
                elif isinstance(data.get("channels"), list):
                    raw_rows = data["channels"]
                elif tool == "storage.status":
                    raw_rows = [{k: data.get(k) for k in
                                 ("capacity_gb", "free_gb", "usable_record_hours", "warning")}]
            if not isinstance(raw_rows, list):
                continue
            clean: list[dict[str, Any]] = []
            for row in raw_rows[:64]:
                if not isinstance(row, dict):
                    continue
                item: dict[str, Any] = {}
                for k in self._QA_SNAPSHOT_KEYS:
                    if k not in row:
                        continue
                    v = row[k]
                    if isinstance(v, str):
                        v = sanitize_display_data(v, 64)
                    elif not isinstance(v, (int, float, bool)) and v is not None:
                        continue
                    item[k] = v
                clean.append(item)
            snap[key] = clean[:64] if key != "storage" else clean[:4]
            used.append(tool)
        return snap, used

    def _try_answer(self, ctx: ChatContext, *, rid: str, ts: int, now=None
                    ) -> dict[str, Any] | None:
        """无法映射为受控指令时，尝试由真实 LLM 做只读问答；不可用/失败返回 None（退回指令引导）。"""
        if not self._qa_available():
            return None
        try:
            t0 = time.monotonic()
            snapshot, used = self._qa_snapshot(ctx)
            raw_text = self.llm_adapter.answer(
                ctx.text, snapshot=snapshot, data_used=used,
                history=list(ctx.history or []), now=now,
            )
            from ai_agent.conversation.qa import sanitize_answer_text
            text = sanitize_answer_text(
                str(raw_text or ""), getattr(config, "QA_MAX_ANSWER_CHARS", 2000))
            if not text:
                return None
        except Exception:  # noqa: BLE001 - 问答失败不抛错，上层退回能力引导
            return None
        answer = {
            "text": text,
            "provider": str(getattr(self.llm_adapter, "provider", "") or "")[:32],
            "model": str(getattr(self.llm_adapter, "model", "") or "")[:80],
            "mode": "qa",
            "grounded": bool(used),
            "data_used": used,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "notice": "以上为 AI 生成回答，仅提供信息与指引，未执行任何设备操作",
        }
        return _envelope(
            code="OK", status=STATUS_SUCCEEDED, message="已回答",
            data={"answer": answer}, answer=answer,
            parsed_intent=None, actions=[], request_id=rid, ts=ts, rejected=False,
        )
    # ---------- 操作结果摘要（F1 第二段）：是否具备 LLM 改写能力 ----------
    def summary_llm_ready(self) -> tuple[bool, str]:
        """返回 (是否可做 LLM 摘要改写, 不可用原因)。nvr_api 据此决定第一段摘要的 pending/final。"""
        s = config.resolve_summary_settings()
        if not s["enabled"] or not s["llm_allowed"]:
            return False, "disabled"
        if not self.llm_enabled or not getattr(self.llm_adapter, "supports_summary", False):
            return False, "not_configured"
        return True, ""

    def run(self, ctx: ChatContext, *, now=None) -> dict[str, Any]:
        """流水线入口：执行 9 步受控流程，并附带 summary_llm 能力标记（nvr_api 读取）。

        summary_llm 只表示「操作完成后是否值得向 ai_agent 发起第二段摘要改写」，
        不参与意图解析、风险判定与执行决策。
        """
        resp = self._run(ctx, now=now)
        if isinstance(resp, dict):
            resp["summary_llm"] = self.summary_llm_ready()[0]
        return resp

    def _run(self, ctx: ChatContext, *, now=None) -> dict[str, Any]:
        rid = ctx.request_id
        ts = now_ms()

        # ---- 步骤 1：输入隔离 + 注入检测（M8） ----
        entry_names: list[str] = []
        raw_auth = ctx.actor_ctx.get("authorized_channels")
        for c in (raw_auth if isinstance(raw_auth, list) else []):
            if isinstance(c, ChannelEntry):
                entry_names.append(c.name or c.alias)
            elif isinstance(c, dict):
                entry_names.append(str(c.get("name") or c.get("alias") or ""))
        isolate(ctx.text, channel_refs=ctx.channel_refs, channel_names=entry_names)
        inj = detect_injection(ctx.text)
        if inj.blocked:
            return _envelope(
                code="PROMPT_INJECTION_BLOCKED", status=STATUS_REJECTED,
                message="检测到不可执行的指令内容，已忽略，仅按原意处理",
                details={"matched": list(inj.matched)}, request_id=rid, ts=ts,
                rejected=True,
            )
        if not (ctx.text or "").strip():
            return _envelope(
                code="PARSE_FAILED", status=STATUS_REJECTED,
                message="没太理解这条指令，可以说：『把 1 号通道改名』『现在有几路离线』",
                request_id=rid, ts=ts, rejected=True,
            )

        # ---- 步骤 2：意图与槽位解析（先取通道目录：LLM 解析需要目录做通道名→id 对应，消歧亦复用） ----
        catalog = self._catalog(ctx)
        parsed, degraded = self._parse(
            ctx.text, catalog=catalog, channel_refs=ctx.channel_refs, now=now,
        )
        if not parsed.intents:
            # 通用 AI 问答：仅信息回答与指引，不产生任何动作；不可用/失败则退回指令引导
            qa_resp = self._try_answer(ctx, rid=rid, ts=ts, now=now)
            if qa_resp is not None:
                return qa_resp
            return _envelope(
                code="PARSE_FAILED", status=STATUS_REJECTED,
                message="没太理解这条指令，可以说：『把 1 号通道改名』『现在有几路离线』，也可以直接提问（如『存储还能录多久？』）",
                request_id=rid, ts=ts, rejected=True,
            )

        # ---- 步骤 3：消歧（M7 禁止猜测） ----
        resolution = self.disambiguator.resolve(
            parsed, catalog, channel_refs=ctx.channel_refs, now=now
        )
        pi = build_parsed_intent(
            resolution,
            parser_version=parsed.parser_version or config.PARSER_VERSION,
            parser_kind=parsed.parser_kind,
            confidence=min(i.confidence for i in parsed.intents),
            degraded=degraded,
        )
        pi_dict = pi.model_dump()
        if resolution.clarification is not None:
            clar = resolution.clarification.model_dump()
            # 「怎么看回放？」这类求方法的提问若被解析成缺参指令并要通道消歧，
            # 未明确提到通道时优先按通用问答回答；带明确通道引用或操作请求仍走消歧反问。
            if (clar.get("reason") == "AMBIGUOUS_CHANNEL"
                    and _asks_howto(ctx.text)
                    and not _has_explicit_channel_ref(parsed)):
                qa_resp = self._try_answer(ctx, rid=rid, ts=ts, now=now)
                if qa_resp is not None:
                    return qa_resp
            return _envelope(
                code=clar["reason"], status=STATUS_NEEDS_CLARIFICATION,
                message=clar["prompt"], data=clar,
                parsed_intent=pi_dict, actions=[], clarification=clar,
                request_id=rid, ts=ts, rejected=False,
            )
        if resolution.error_code:
            # 问句形态且未明确指定通道（如「怎么看回放？」被解析成缺参指令）→ 优先作为通用问答回答；
            # 用户明确提到了不存在的通道（如「打开 99 号通道预览」）仍按 CHANNEL_NOT_FOUND 拒绝。
            if (resolution.error_code == "CHANNEL_NOT_FOUND"
                    and _asks_howto(ctx.text)
                    and not _has_explicit_channel_ref(parsed)):
                qa_resp = self._try_answer(ctx, rid=rid, ts=ts, now=now)
                if qa_resp is not None:
                    return qa_resp
            return _envelope(
                code=resolution.error_code, status=STATUS_REJECTED,
                message=resolution.error_message or "参数不合法",
                request_id=rid, ts=ts, rejected=True,
            )

        # ---- 步骤 4/5/6：权限预检 + 静态风险判定 + 护栏路由 ----
        decision = self.router.route(resolution.actions, ctx.actor_ctx, parsed)
        if decision.kind == "blocked_high_risk":
            return _envelope(
                code=decision.code, status=STATUS_REJECTED, message=decision.reason,
                parsed_intent=pi_dict, actions=[], request_id=rid, ts=ts, rejected=True,
            )
        if decision.kind == "forbidden":
            return _envelope(
                code="FORBIDDEN", status=STATUS_REJECTED, message=decision.reason,
                parsed_intent=pi_dict, actions=[], request_id=rid, ts=ts, rejected=True,
            )

        action_dicts = [a.model_dump() for a in decision.actions]

        # 撤销：默认决策模式下交由 nvr_api /api/agent/undo 执行，这里只下发 action_hint
        if decision.kind == "undo":
            if self.self_execute:
                ures = self.tool_client.undo("", ctx.auth_headers)
                return _envelope(
                    code="OK" if ures.success else ures.code,
                    status=STATUS_UNDONE if ures.success else STATUS_REJECTED,
                    message=ures.message or ("已撤销上一步操作" if ures.success else "撤销失败"),
                    data={"parsed_intent": pi_dict, "undo_result": ures.data},
                    parsed_intent=pi_dict, actions=[], request_id=rid, ts=ts,
                    rejected=not ures.success, action_hint="undo",
                )
            return _envelope(
                code="OK", status=STATUS_SUCCEEDED, message="已解析撤销上一步",
                data={"parsed_intent": pi_dict, "action_hint": "undo"},
                parsed_intent=pi_dict, actions=[], request_id=rid, ts=ts,
                rejected=False, action_hint="undo",
            )

        # 中风险批量 >1 通道 → ConfirmCard(medium)（FR-15 Ask first）
        if decision.kind == "confirm_medium":
            card = decision.confirm_card
            assert card is not None
            card_dict = card.model_dump()
            card_dict["parsed_intent"] = pi_dict
            return _envelope(
                code="CONFIRM_REQUIRED", status=STATUS_CONFIRM_REQUIRED,
                message=decision.reason, data=card_dict,
                parsed_intent=pi_dict, actions=action_dicts,
                confirm_card=card.model_dump(), request_id=rid, ts=ts, rejected=False,
            )

        # parse_only：仅返回卡片 A，不触发任何执行
        if ctx.mode == "parse_only":
            return _envelope(
                code="OK", status=STATUS_SUCCEEDED, message="仅解析，未执行",
                data={"parsed_intent": pi_dict, "actions": action_dicts, "mode": "parse_only"},
                parsed_intent=pi_dict, actions=action_dicts,
                request_id=rid, ts=ts, rejected=False,
            )

        # ---- 默认决策模式：交给 nvr_api.tool_gateway 执行（权威审计/幂等/二次确认） ----
        if not self.self_execute:
            return _envelope(
                code="OK", status=STATUS_SUCCEEDED, message="已解析为受控动作清单",
                data={"parsed_intent": pi_dict, "actions": action_dicts,
                      "mode": "decision"},
                parsed_intent=pi_dict, actions=action_dicts,
                request_id=rid, ts=ts, rejected=False,
            )

        # ---- SELF_EXECUTE=1：ai_agent 经 tool_client 自行执行并组回执（FR-17 失败即停） ----
        receipts: list[Receipt] = []
        query_result = None
        stopped = False
        for idx, action in enumerate(decision.actions):
            if stopped:
                receipts.append(Receipt(
                    action_index=idx, tool=action.tool, result="not_executed",
                    code="NOT_EXECUTED", message="前序动作失败，按失败即停未执行",
                    suggestion="修正后重试或选择跳过继续", fail_fast=True, audited=True,
                ))
                continue
            spec = get_tool_spec(action.tool)
            res = self.tool_client.invoke(
                action.tool, action.params, ctx.actor_ctx,
                idempotency_key=f"{rid}:{idx}:{action.tool}",
                auth_headers=ctx.auth_headers,
            )
            undo_unavail = None if (spec and spec.undoable) else "该操作无可用撤销快照"
            if res.success:
                receipts.append(Receipt(
                    action_index=idx, tool=action.tool, result="success",
                    code="OK", message=res.message or "操作成功",
                    fail_fast=True, audited=True,
                    undo_available=bool(spec and spec.undoable),
                    undo_unavailable_reason=undo_unavail,
                ))
                if res.query_result is not None and query_result is None:
                    query_result = res.query_result
            else:
                stopped = True
                receipts.append(Receipt(
                    action_index=idx, tool=action.tool, result="failed",
                    code=res.code, message=res.message,
                    suggestion="请检查设备/参数后重试，或转传统界面人工接管",
                    fail_fast=True, audited=True,
                    undo_available=bool(spec and spec.undoable),
                    undo_unavailable_reason=undo_unavail,
                ))
        failed = any(r.result != "success" for r in receipts)
        data: dict[str, Any] = {
            "parsed_intent": pi_dict,
            "receipts": [r.model_dump() for r in receipts],
            "mode": "self_execute",
        }
        if query_result is not None:
            data["query_result"] = query_result.model_dump()
        return _envelope(
            code="PARTIAL_FAILURE" if failed else "OK",
            status=STATUS_PARTIAL_SUCCESS if failed else STATUS_SUCCEEDED,
            message="部分动作失败，已失败即停" if failed else "操作成功",
            data=data, parsed_intent=pi_dict,
            actions=[],  # 已由本进程执行，禁止 nvr_api 重复执行
            request_id=rid, ts=ts, rejected=False,
        )
