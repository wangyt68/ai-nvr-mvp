"""F2 查询一句话结论：事实包、确定性模板与防幻觉校验（shared.query_guard / presenter）。"""
from __future__ import annotations

import json

from nvr_api.tool_gateway import presenter
from shared.query_guard import (
    QUERY_NOTICE_LLM, QUERY_NOTICE_TEMPLATE, validate_query_summary,
)


def _channels_qr(rows, tool="device.status"):
    return {"tool": tool, "columns": ["id", "name", "status", "recording"], "rows": rows,
            "caliber_note": "", "audited": True}


def _storage_qr(**kw):
    row = {"capacity_gb": 1000.0, "free_gb": 600.0, "usable_record_hours": 120.0, "warning": False}
    row.update(kw)
    return {"tool": "storage.status", "columns": list(row.keys()), "rows": [row],
            "caliber_note": "估算", "audited": True}


def _events_qr(rows):
    return {"tool": "event.query",
            "columns": ["id", "channel_id", "ts", "type", "severity", "ack_status", "description"],
            "rows": rows, "caliber_note": "", "audited": True}


def _records_qr(rows):
    return {"tool": "record.query", "columns": ["channel_id", "start", "end", "size_bytes"],
            "rows": rows, "caliber_note": "", "audited": True}


def _facts(*qrs):
    return presenter.build_query_facts(list(qrs))


def test_channels_offline_template_names_the_offline_channel():
    facts = _facts(_channels_qr([
        {"id": 1, "name": "东门", "status": "online", "recording": True},
        {"id": 2, "name": "西门", "status": "offline", "recording": False},
        {"id": 3, "name": "仓库", "status": "online", "recording": False},
    ]))
    text = presenter.render_query_summary_template(facts)
    assert text == "共 3 路通道：2 路在线，1 路离线（「西门」）。"
    ok, reason = validate_query_summary(text, facts)
    assert ok, reason
    item = facts["items"][0]
    assert item["query_kind"] == "channels" and item["total"] == 3
    assert item["offline"] == 1 and item["offline_names"] == ["西门"]


def test_all_online_with_recording_count():
    facts = _facts(_channels_qr([
        {"id": 1, "name": "东门", "status": "online", "recording": True},
        {"id": 2, "name": "西门", "status": "online", "recording": False},
    ]))
    text = presenter.render_query_summary_template(facts)
    assert text == "共 2 路通道，全部在线，其中 1 路正在录像。"
    assert validate_query_summary(text, facts)[0]


def test_many_offline_channels_are_summarised():
    rows = [{"id": 1, "name": "东门", "status": "offline", "recording": False},
            {"id": 2, "name": "西门", "status": "offline", "recording": False},
            {"id": 3, "name": "仓库", "status": "offline", "recording": False},
            {"id": 4, "name": "后院", "status": "offline", "recording": False}]
    facts = _facts(_channels_qr(rows))
    text = presenter.render_query_summary_template(facts)
    assert text == "共 4 路通道：0 路在线，4 路离线（「东门」等 4 路）。"
    assert validate_query_summary(text, facts)[0]


def test_empty_channel_list_and_empty_device_status():
    facts = _facts(_channels_qr([], tool="channel.list"))
    assert presenter.render_query_summary_template(facts) == "当前还没有配置任何通道。"
    assert validate_query_summary(presenter.render_query_summary_template(facts), facts)[0]
    facts2 = _facts(_channels_qr([]))
    assert presenter.render_query_summary_template(facts2) == "当前没有可查询的通道。"
    assert validate_query_summary(presenter.render_query_summary_template(facts2), facts2)[0]


def test_storage_template_normal_and_warning():
    facts = _facts(_storage_qr())
    text = presenter.render_query_summary_template(facts)
    assert text == "存储剩余 600 GB（共 1000 GB），约可录 120 小时，无容量告警。"
    assert validate_query_summary(text, facts)[0]

    facts_w = _facts(_storage_qr(free_gb=10.5, usable_record_hours=12.5, warning="free space low"))
    text_w = presenter.render_query_summary_template(facts_w)
    assert text_w == "存储剩余 10.5 GB（共 1000 GB），约可录 12.5 小时，存在容量告警，请及时清理或扩容。"
    assert validate_query_summary(text_w, facts_w)[0]


def test_events_template_mixed_and_empty():
    facts = _facts(_events_qr([
        {"id": 1, "channel_id": 1, "ts": 1, "type": "motion_detection", "severity": "critical"},
        {"id": 2, "channel_id": 1, "ts": 2, "type": "video_loss", "severity": "warning"},
        {"id": 3, "channel_id": 2, "ts": 3, "type": "motion_detection", "severity": "info"},
    ]))
    text = presenter.render_query_summary_template(facts)
    assert text == "共 3 条事件：严重 1 条、警告 1 条、提示 1 条。"
    assert validate_query_summary(text, facts)[0]

    empty = _facts(_events_qr([]))
    text_e = presenter.render_query_summary_template(empty)
    assert text_e == "该时段内没有查询到事件。"
    assert validate_query_summary(text_e, empty)[0]


def test_records_template_with_data_and_empty():
    facts = _facts(_records_qr([
        {"channel_id": 1, "start": 1798329600000, "end": 1798331400000, "size_bytes": 1048576},
        {"channel_id": 1, "start": 1798331400000, "end": 1798333200000, "size_bytes": 1048576},
    ]))
    text = presenter.render_query_summary_template(facts)
    assert text.startswith("查询到 2 个录像片段，合计 2.0 MB，覆盖 ")
    assert text.endswith("。")
    assert validate_query_summary(text, facts)[0]

    empty = _facts(_records_qr([]))
    text_e = presenter.render_query_summary_template(empty)
    assert text_e == "该时段内没有查询到录像片段。"
    assert validate_query_summary(text_e, empty)[0]


def test_multi_query_merged_and_bounded():
    facts = _facts(
        _channels_qr([
            {"id": 1, "name": "东门", "status": "online", "recording": True},
            {"id": 2, "name": "西门", "status": "offline", "recording": False},
        ]),
        _storage_qr(free_gb=190.51, capacity_gb=952.55, usable_record_hours=1174.71),
    )
    text = presenter.render_query_summary_template(facts)
    assert text.startswith("共 2 路通道：1 路在线，1 路离线（「西门」）。存储剩余 ")
    assert "无容量告警" in text and "存在容量告警" not in text
    assert len(text) <= 160
    ok, reason = validate_query_summary(text, facts, max_chars=160)
    assert ok, reason


def test_query_facts_do_not_leak_sensitive_fields():
    rows = [{"id": 1, "name": "东门", "status": "online", "recording": True,
             "protocol": "RTSP", "ip": "192.168.1.10",
             "main_stream_url": "rtsp://admin:secret@192.168.1.10:554/1",
             "credential_ref": "cred_abc", "password": "p@ssw0rd"}]
    facts = _facts(_channels_qr(rows))
    blob = json.dumps(facts, ensure_ascii=False)
    for secret in ("192.168.1.10", "rtsp://", "secret", "cred_abc", "p@ssw0rd", "password"):
        assert secret not in blob


def test_query_summary_builder_statuses_and_notice():
    facts = _facts(_storage_qr())
    final = presenter.build_query_summary(facts, llm_ready=False, allow_llm=True, include_facts=True)
    assert final["mode"] == "template" and final["status"] == "final"
    assert final["notice"] == QUERY_NOTICE_TEMPLATE
    assert final["facts"]["kind"] == "query_result"

    pending = presenter.build_query_summary(facts, llm_ready=True, allow_llm=True)
    assert pending["status"] == "pending" and "facts" not in pending

    no_llm = presenter.build_query_summary(facts, llm_ready=True, allow_llm=False)
    assert no_llm["status"] == "final"
    assert QUERY_NOTICE_LLM != QUERY_NOTICE_TEMPLATE


def test_validate_query_summary_rejects_action_claims_and_bad_format():
    facts = _facts(_channels_qr([
        {"id": 1, "name": "东门", "status": "online", "recording": False},
    ]))
    bad = [
        ("已把 1 号通道改名为北门。", "action_overclaim"),
        ("操作成功，共 1 路通道在线。", "action_overclaim"),
        ("共 1 路通道，状态见 device.status。", "internal_identifier"),
        ("共 1 路通道，全部在线\n第二行", "format"),
        ("- 共 1 路通道，全部在线", "format"),
        ("```共 1 路通道，全部在线```", "format"),
        ("共 1 路通道，已删除全部录像。", "forbidden_action"),
        ("", "empty"),
    ]
    for text, want in bad:
        ok, reason = validate_query_summary(text, facts)
        assert not ok and reason == want, (text, ok, reason)
    long_text = "共 1 路通道，全部在线。" + "补" * 200
    assert validate_query_summary(long_text, facts, max_chars=80) == (False, "too_long")


def test_validate_query_summary_rejects_number_entity_and_consistency_violations():
    facts = _facts(_channels_qr([
        {"id": 1, "name": "东门", "status": "online", "recording": False},
        {"id": 2, "name": "西门", "status": "offline", "recording": False},
    ]))
    cases = [
        ("共 99 路通道：1 路在线，1 路离线（「西门」）。", "number_mismatch"),
        ("共 2 路通道：1 路在线。", "offline_missing"),
        ("共 2 路通道：1 路在线，1 路离线（「北门」）。", "name_mismatch"),
    ]
    for text, want in cases:
        ok, reason = validate_query_summary(text, facts)
        assert not ok and reason == want, (text, ok, reason)

    # 通道号实体：3 是总数里出现过的数字，但不是任何通道的 id → channel_mismatch
    facts_ids = _facts(_channels_qr([
        {"id": 1, "name": "东门", "status": "online", "recording": False},
        {"id": 2, "name": "西门", "status": "online", "recording": False},
        {"id": 4, "name": "仓库", "status": "offline", "recording": False},
    ]))
    ok, reason = validate_query_summary("共 3 路通道：2 路在线，3 号通道离线。", facts_ids)
    assert not ok and reason == "channel_mismatch", reason

    # 全部在线时不得声称有离线
    online_facts = _facts(_channels_qr([
        {"id": 1, "name": "东门", "status": "online", "recording": False},
    ]))
    ok, reason = validate_query_summary("共 1 路通道，1 路离线。", online_facts)
    assert not ok and reason == "offline_contradiction", reason
    # 有离线时不得说全部在线
    ok, reason = validate_query_summary("共 2 路通道，全部通道在线。", facts)
    assert not ok and reason == "offline_contradiction", reason
    # 未录制时不得声称正在录像
    ok, reason = validate_query_summary("共 1 路通道，全部在线，其中 1 路正在录像。", online_facts)
    assert not ok and reason == "recording_contradiction", reason


def test_validate_query_summary_storage_and_count_consistency():
    facts_ok = _facts(_storage_qr(warning=False))
    assert validate_query_summary("存储剩余 600 GB（共 1000 GB），无容量告警。", facts_ok)[0]
    ok, reason = validate_query_summary("存储剩余 600 GB，存在容量告警。", facts_ok)
    assert not ok and reason == "warning_contradiction", reason

    facts_warn = _facts(_storage_qr(warning=True))
    ok, reason = validate_query_summary("存储剩余 600 GB，无容量告警。", facts_warn)
    assert not ok and reason == "warning_missing", reason

    facts_events = _facts(_events_qr([]))
    ok, reason = validate_query_summary("查询到了一些事件。", facts_events)
    assert not ok and reason == "empty_contradiction", reason
    ok, reason = validate_query_summary("该时段内没有事件。", facts_events)
    assert ok, reason

    facts_rec = _facts(_records_qr([
        {"channel_id": 1, "start": 1798329600000, "end": 1798333200000, "size_bytes": 2048},
    ]))
    ok, reason = validate_query_summary("查询到录像片段。", facts_rec)
    assert not ok and reason == "count_missing", reason
