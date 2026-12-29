"""操作结果摘要（F1）模板渲染、事实包脱敏与防幻觉校验单元测试（纯离线）。"""
from __future__ import annotations

import json

import pytest

from nvr_api.tool_gateway import presenter
from shared.summary_guard import (
    SUMMARY_NOTICE_TEMPLATE, sanitize_summary_text, validate_summary,
)

NAMES = {1: "东门", 2: "西门", 3: "仓库"}


def _receipt(idx: int, tool: str, result: str, **extra):
    base = {"action_index": idx, "tool": tool, "result": result, "code": "OK", "message": ""}
    base.update(extra)
    return base


def _action(tool: str, params: dict):
    return {"tool": tool, "params": params, "target_channels": [], "impact_channel_count": 1}


# ------------------------------------------------------------------ 模板：各结果状态
def test_template_single_success_rename_with_undo():
    facts = presenter.build_facts(
        status="SUCCEEDED", code="OK",
        receipts=[_receipt(0, "channel.rename", "success", undo_available=True, snapshot_id="s1")],
        actions=[_action("channel.rename", {"channel_id": 1, "new_name": "北门"})],
        channel_names=NAMES,
    )
    summary = presenter.build_result_summary(facts)
    assert summary["text"] == "已把「东门」改名为「北门」，操作已记入审计，可以随时撤销。"
    assert summary["mode"] == "template" and summary["status"] == "final"
    assert summary["notice"] == SUMMARY_NOTICE_TEMPLATE
    assert "facts" not in summary
    old, new, _ = (facts["actions"][0]["params_display"]["channel"],
                   facts["actions"][0]["params_display"]["new_name"], None)
    assert "号通道" not in old and new == "北门"
    assert validate_summary(summary["text"], facts)[0] is True


def test_template_without_undo_snapshot_does_not_promise_undo():
    facts = presenter.build_facts(
        status="SUCCEEDED", code="OK",
        receipts=[_receipt(0, "channel.rename", "success")],
        actions=[_action("channel.rename", {"channel_id": 1, "new_name": "北门"})],
        channel_names=NAMES,
    )
    text = presenter.render_summary_template(facts)
    assert text == "已把「东门」改名为「北门」，操作已记入审计。"
    assert "可以随时撤销" not in text
    assert validate_summary(text, facts)[0] is True


@pytest.mark.parametrize("tool,params,expected", [
    ("record.set_policy",
     {"channel_ids": [1, 2], "policy": {"type": "event"}},
     "已将「东门」、「西门」的录像策略设为移动侦测录像，操作已记入审计，可以随时撤销。"),
    ("event.set_rule",
     {"channel_ids": [1], "rule": {"enabled": True}},
     "已为「东门」更新布防规则（已启用），操作已记入审计，可以随时撤销。"),
    ("preview.set_layout", {"layout": 4, "channel_ids": [1, 2]}, "已切换为四分屏预览。"),
    ("preview.open", {"channel_id": 2}, "已打开「西门」的实时预览。"),
    ("playback.open",
     {"channel_id": 1, "time_range": {"start": 1798329600000, "end": 1798333200000}},
     "已打开「东门」在 "),
])
def test_template_single_success_by_tool(tool, params, expected):
    undo = "撤销" in expected
    facts = presenter.build_facts(
        status="SUCCEEDED", code="OK",
        receipts=[_receipt(0, tool, "success", undo_available=undo)],
        actions=[_action(tool, params)],
        channel_names=NAMES,
    )
    text = presenter.render_summary_template(facts)
    if expected.endswith("在 "):
        assert text.startswith(expected) and text.endswith("的录像回放。")
    else:
        assert text == expected
    assert validate_summary(text, facts)[0] is True


def test_template_multi_success():
    actions = [_action("channel.rename", {"channel_id": 1, "new_name": "北门"}),
               _action("record.set_policy", {"channel_ids": [2], "policy": {"type": "continuous"}})]
    receipts = [_receipt(0, "channel.rename", "success", undo_available=True),
                _receipt(1, "record.set_policy", "success", undo_available=True)]
    facts = presenter.build_facts(status="SUCCEEDED", code="OK", receipts=receipts,
                                  actions=actions, channel_names=NAMES)
    text = presenter.render_summary_template(facts)
    assert text == ("已完成 2 项操作：重命名通道、设置录像策略（涉及 2 路通道），"
                    "可点击「撤销上一步」恢复。")
    assert validate_summary(text, facts)[0] is True


def test_template_partial_failure_quotes_reason_and_remaining():
    actions = [_action("record.set_policy",
                       {"channel_ids": [1, 2, 3], "policy": {"type": "continuous"}})]
    receipts = [
        _receipt(0, "record.set_policy", "success", undo_available=True),
        _receipt(1, "record.set_policy", "failed", code="CHANNEL_OFFLINE",
                 message="已执行 1/3；2 号通道当前离线，已停止，可重试或跳过继续",
                 suggestion="请检查通道状态后重试，或在传统界面手动配置"),
        _receipt(2, "record.set_policy", "not_executed", code="PARTIAL_FAILURE",
                 message="前序步骤失败，按失败即停策略未执行"),
    ]
    facts = presenter.build_facts(status="PARTIAL_SUCCESS", code="PARTIAL_FAILURE",
                                  receipts=receipts, actions=actions, channel_names=NAMES)
    text = presenter.render_summary_template(facts)
    assert text == ("共 3 项操作，已完成 1 项；第 2 项「设置录像策略」未成功："
                    "已执行 1/3；2 号通道当前离线，已停止，可重试或跳过继续。"
                    "其余 1 项按失败即停未执行。")
    assert validate_summary(text, facts)[0] is True


def test_template_all_failed_and_rejected():
    actions = [_action("record.set_policy",
                       {"channel_ids": [2], "policy": {"type": "continuous"}})]
    facts = presenter.build_facts(
        status="REJECTED", code="CHANNEL_OFFLINE",
        receipts=[_receipt(0, "record.set_policy", "failed", code="CHANNEL_OFFLINE",
                           message="设备响应超时（2 号通道）",
                           suggestion="请检查设备/参数后重试，或转传统界面人工接管")],
        actions=actions, channel_names=NAMES,
    )
    text = presenter.render_summary_template(facts)
    assert text == ("「设置录像策略」没有执行成功：设备响应超时（2 号通道）。"
                    "请检查设备/参数后重试，或转传统界面人工接管。")
    assert validate_summary(text, facts)[0] is True

    facts2 = presenter.build_facts(
        status="REJECTED", code="HIGH_RISK_BLOCKED",
        receipts=[_receipt(0, "storage.format", "rejected", code="HIGH_RISK_BLOCKED",
                           message="此操作不在 AI 可执行范围内")],
        actions=[], channel_names=NAMES,
    )
    text2 = presenter.render_summary_template(facts2)
    assert text2 == "「系统操作」被拒绝，未执行：此操作不在 AI 可执行范围内。"
    assert validate_summary(text2, facts2)[0] is True


def test_template_confirm_pending_and_undo():
    actions = [_action("record.set_policy",
                       {"channel_ids": [1, 2], "policy": {"type": "continuous"}})]
    facts = presenter.build_confirm_facts(actions, NAMES)
    summary = presenter.build_result_summary(facts, llm_ready=True, allow_llm=False)
    assert summary["text"] == "这项操作涉及 2 路通道，需要你确认后才会执行，目前没有改动任何配置。"
    assert summary["status"] == "final"  # 待确认不调 LLM
    assert validate_summary(summary["text"], facts)[0] is True

    ok_facts = presenter.build_undo_facts(ok=True, code="OK",
                                          restored_labels=["东门"], undo_of="重命名通道")
    ok_text = presenter.render_summary_template(ok_facts)
    assert ok_text == "已按操作前快照撤销，恢复了「东门」的配置。"
    assert validate_summary(ok_text, ok_facts)[0] is True

    fail_facts = presenter.build_undo_facts(ok=False, code="UNDO_UNAVAILABLE",
                                            restored_labels=[],
                                            message="该操作已无法自动撤销，请在传统界面手动调整")
    fail_text = presenter.render_summary_template(fail_facts)
    assert fail_text.startswith("撤销没有成功：该操作已无法自动撤销")
    assert fail_text.endswith("原配置保持不变。")
    assert validate_summary(fail_text, fail_facts)[0] is True


def test_result_summary_pending_only_when_llm_ready():
    facts = presenter.build_facts(
        status="SUCCEEDED", code="OK",
        receipts=[_receipt(0, "channel.rename", "success", undo_available=True)],
        actions=[_action("channel.rename", {"channel_id": 1, "new_name": "北门"})],
        channel_names=NAMES,
    )
    assert presenter.build_result_summary(facts, llm_ready=False)["status"] == "final"
    s = presenter.build_result_summary(facts, llm_ready=True, include_facts=True)
    assert s["status"] == "pending" and s["facts"] is facts


# ------------------------------------------------------------------ 事实包脱敏
def test_facts_exclude_sensitive_fields():
    actions = [_action("channel.rename", {
        "channel_id": 1, "new_name": "北门", "ip": "192.168.1.10",
        "main_stream_url": "rtsp://admin:secret@192.168.1.10/live",
        "credential_ref": "env:CAM_SECRET", "password": "p@ssw0rd", "token": "tok_123",
    })]
    facts = presenter.build_facts(
        status="SUCCEEDED", code="OK",
        receipts=[_receipt(0, "channel.rename", "success", undo_available=True)],
        actions=actions, channel_names=NAMES,
    )
    blob = json.dumps(facts, ensure_ascii=False)
    for leaked in ("192.168.1.10", "rtsp://", "CAM_SECRET", "p@ssw0rd", "tok_123", "credential_ref"):
        assert leaked not in blob
    assert set(facts["actions"][0]["params_display"].keys()) == {"channel", "new_name"}


# ------------------------------------------------------------------ 净化与校验
def test_sanitize_summary_text_normalizes():
    raw = '  "已把「东门」改名为「北门」，\n\n操作已记入\x07审计。\t "  '
    out = sanitize_summary_text(raw)
    assert out == "已把「东门」改名为「北门」， 操作已记入审计。"
    assert "\n" not in out and "\x07" not in out
    assert sanitize_summary_text(None) == ""


def _ok_facts(**over):
    facts = presenter.build_facts(
        status="SUCCEEDED", code="OK",
        receipts=[_receipt(0, "channel.rename", "success", undo_available=True)],
        actions=[_action("channel.rename", {"channel_id": 1, "new_name": "北门"})],
        channel_names=NAMES,
    )
    facts.update(over)
    return facts


def test_validate_rejects_contradictions_and_bad_format():
    facts_ok = _ok_facts()
    ok, reason = validate_summary("改名失败，请重试。", facts_ok)
    assert ok is False and reason == "status_contradiction"
    ok, reason = validate_summary("已把「东门」改名为「北门」，可以随时撤销。", _ok_facts(undo_available=False))
    assert ok is False and reason == "undo_contradiction"
    ok, reason = validate_summary("已把 9 号通道改名为北门，操作已记入审计。", facts_ok)
    assert ok is False and reason == "channel_mismatch"
    ok, reason = validate_summary("已把「东门」改名为「北门」，调用 channel.rename 完成。", facts_ok)
    assert ok is False and reason == "internal_identifier"
    ok, reason = validate_summary("已把「东门」改名为「北门」，已删除全部录像。", facts_ok)
    assert ok is False and reason == "forbidden_action"
    ok, reason = validate_summary("```json\n已改名\n```", facts_ok)
    assert ok is False and reason == "format"
    ok, reason = validate_summary("- 已改名\n- 已审计", facts_ok)
    assert ok is False and reason == "format"
    ok, reason = validate_summary("字" * 200, facts_ok)
    assert ok is False and reason == "too_long"
    ok, reason = validate_summary("  ", facts_ok)
    assert ok is False and reason == "empty"

    # 部分失败被说成全部成功 → 拒收
    partial = presenter.build_facts(
        status="PARTIAL_SUCCESS", code="PARTIAL_FAILURE",
        receipts=[_receipt(0, "record.set_policy", "success"),
                  _receipt(1, "record.set_policy", "failed", message="设备离线"),
                  _receipt(2, "record.set_policy", "not_executed")],
        actions=[_action("record.set_policy", {"channel_ids": [1, 2, 3],
                                               "policy": {"type": "continuous"}})],
        channel_names=NAMES,
    )
    ok, reason = validate_summary("已全部完成，共 3 项操作。", partial)
    assert ok is False and reason == "all_success_overclaim"
    # 存在 not_executed 但未说明「其余未执行」→ 拒收
    ok, reason = validate_summary("共 3 项操作，已完成 1 项；第 2 项未成功：设备离线。", partial)
    assert ok is False and reason == "not_executed_missing"
    # 失败被说成成功 → 拒收
    failed = presenter.build_facts(
        status="REJECTED", code="CHANNEL_OFFLINE",
        receipts=[_receipt(0, "record.set_policy", "failed", message="设备离线")],
        actions=[_action("record.set_policy", {"channel_ids": [1],
                                               "policy": {"type": "continuous"}})],
        channel_names=NAMES,
    )
    ok, reason = validate_summary("「设置录像策略」已成功完成。", failed)
    assert ok is False and reason == "status_contradiction"


def test_all_rendered_templates_pass_validation():
    """确定性模板自身必须 100% 通过防幻觉校验（模板即兜底层，不能被自己的校验拒收）。"""
    scenarios = []

    def add(facts):
        scenarios.append(facts)
        assert render_and_validate(facts)

    def render_and_validate(facts):
        text = presenter.render_summary_template(facts)
        if not text:
            return True
        return validate_summary(text, facts)[0]

    add(presenter.build_facts(
        status="SUCCEEDED", code="OK",
        receipts=[_receipt(0, "channel.rename", "success", undo_available=True)],
        actions=[_action("channel.rename", {"channel_id": 1, "new_name": "北门"})],
        channel_names=NAMES))
    add(presenter.build_facts(
        status="SUCCEEDED", code="OK",
        receipts=[_receipt(0, "channel.rename", "success")],
        actions=[_action("channel.rename", {"channel_id": 1, "new_name": "北门"})],
        channel_names=NAMES))
    add(presenter.build_facts(
        status="SUCCEEDED", code="OK",
        receipts=[_receipt(0, "channel.rename", "success", undo_available=True),
                  _receipt(1, "record.set_policy", "success", undo_available=True)],
        actions=[_action("channel.rename", {"channel_id": 1, "new_name": "北门"}),
                 _action("record.set_policy", {"channel_ids": [2], "policy": {"type": "event"}})],
        channel_names=NAMES))
    add(presenter.build_facts(
        status="PARTIAL_SUCCESS", code="PARTIAL_FAILURE",
        receipts=[_receipt(0, "record.set_policy", "success", undo_available=True),
                  _receipt(1, "record.set_policy", "failed", code="CHANNEL_OFFLINE",
                           message="已执行 1/3；2 号通道当前离线，已停止，可重试或跳过继续",
                           suggestion="请检查通道状态后重试，或在传统界面手动配置"),
                  _receipt(2, "record.set_policy", "not_executed", code="PARTIAL_FAILURE")],
        actions=[_action("record.set_policy", {"channel_ids": [1, 2, 3],
                                               "policy": {"type": "continuous"}})],
        channel_names=NAMES))
    add(presenter.build_facts(
        status="REJECTED", code="CHANNEL_OFFLINE",
        receipts=[_receipt(0, "record.set_policy", "failed", code="CHANNEL_OFFLINE",
                           message="设备响应超时（2 号通道）",
                           suggestion="请检查设备/参数后重试，或转传统界面人工接管")],
        actions=[_action("record.set_policy", {"channel_ids": [2],
                                               "policy": {"type": "continuous"}})],
        channel_names=NAMES))
    add(presenter.build_facts(
        status="REJECTED", code="HIGH_RISK_BLOCKED",
        receipts=[_receipt(0, "storage.format", "rejected", code="HIGH_RISK_BLOCKED",
                           message="此操作不在 AI 可执行范围内")],
        actions=[], channel_names=NAMES))
    add(presenter.build_confirm_facts(
        [_action("record.set_policy", {"channel_ids": [1, 2], "policy": {"type": "continuous"}})],
        NAMES))
    add(presenter.build_undo_facts(ok=True, code="OK", restored_labels=["东门"],
                                   undo_of="重命名通道"))
    add(presenter.build_undo_facts(ok=False, code="UNDO_UNAVAILABLE", restored_labels=[],
                                   message="该操作已无法自动撤销，请在传统界面手动调整"))
    assert len(scenarios) == 9
