"""media_daemon 自测：ffmpeg 模拟源 copy 转封装 MP4 分片 + /internal/status 结构。"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from media_daemon import config
from media_daemon.playback_svc import capture_frame, resolve_playback_file
from media_daemon.recorder import (
    build_copy_command, enforce_retention, index_segments, record_mock_segments,
    should_record_now,
)
from media_daemon.device_access import ChannelState, HeartbeatRegistry

# 依赖真实 ffmpeg/ffprobe 的用例：环境缺少二进制时跳过而非失败（CI 已显式安装 ffmpeg）
_NEED_FFMPEG = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="需要 ffmpeg/ffprobe 可执行文件",
)


def test_build_copy_command_never_reencodes():
    cmd = build_copy_command(["-f", "mpegts", "-i", "pipe:0"], "seg_%04d.mp4", 2)
    assert "-c" in cmd and cmd[cmd.index("-c") + 1] == "copy"
    assert "-f" in cmd and "segment" in cmd
    assert "segment_time" in " ".join(cmd)
    for forbidden in ("libx264", "libx265", "-c:v", "-c:a"):
        assert forbidden not in cmd


@_NEED_FFMPEG
def test_ffmpeg_mock_source_generates_copy_remuxed_mp4_segments(tmp_path):
    segs = record_mock_segments(901, duration_sec=6.0, segment_sec=2, out_dir=tmp_path)
    assert len(segs) >= 2
    for seg in segs:
        assert seg.suffix == ".mp4"
        assert seg.stat().st_size > 1000
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name",
             "-of", "csv=p=0", str(seg)],
            capture_output=True, text=True, timeout=15,
        )
        assert probe.returncode == 0
        assert "h264" in probe.stdout  # 主码流直拷，未重编码为其他编码


@_NEED_FFMPEG
def test_index_and_playback_and_snapshot(tmp_path):
    # record_mock_segments 写入 tmp_path（测试隔离，不污染真实媒体目录）；
    # 索引/回放/抓图通过 channel_dir 覆盖定位到 tmp_path
    segs = record_mock_segments(902, duration_sec=5.0, segment_sec=2, out_dir=tmp_path)
    assert segs
    indexed = index_segments(902, channel_dir=tmp_path)
    assert len(indexed) >= 2
    assert indexed[0].end > indexed[0].start
    merged = resolve_playback_file(902, indexed[0].start, indexed[-1].end,
                                   channel_dir=tmp_path)
    assert merged is not None and merged.is_file()
    jpeg = capture_frame(902, indexed[0].start + 200, channel_dir=tmp_path)
    assert jpeg and jpeg[:3] == b"\xff\xd8\xff"


def test_record_plan_matches_schedule():
    ch = ChannelState(channel_id=1, status="online", enabled=True)
    from datetime import datetime
    wed_10 = datetime(2025, 1, 1, 10, 0)  # 周三
    assert should_record_now(ch, None, wed_10) is True
    assert should_record_now(ch, {
        "status": "active", "policy_type": "scheduled",
        "weekdays": [3], "time_ranges": [{"start": "09:00", "end": "11:00"}],
    }, wed_10) is True
    assert should_record_now(ch, {
        "status": "active", "policy_type": "scheduled",
        "weekdays": [3], "time_ranges": [{"start": "12:00", "end": "13:00"}],
    }, wed_10) is False
    assert should_record_now(ChannelState(1, status="offline"), None, wed_10) is False


def test_internal_status_and_storage_structure(tmp_path, monkeypatch):
    """契约：/internal/* 直接返回裸数据对象（nvr_api.media_client 按顶层键读取）。"""
    monkeypatch.setattr(config, "NVR_MEDIA_DIR", str(tmp_path / "media"))
    with TestClient(_app_for_test(tmp_path)) as client:
        r = client.get("/healthz")
        assert r.status_code == 200
        assert r.json()["process"] == "media_daemon"
        assert r.json()["ai_dependency"] is False

        r = client.get("/internal/status")
        assert r.status_code == 200
        data = r.json()
        for key in ("total", "online", "offline", "channels"):
            assert key in data
        assert data["total"] == data["online"] + data["offline"]
        assert data["total"] >= 1

        r = client.get("/internal/storage")
        assert r.status_code == 200
        s = r.json()
        for key in ("capacity_gb", "free_gb", "usable_record_hours", "warning"):
            assert key in s
        assert s["capacity_gb"] > 0


def test_internal_recordings_and_control(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "NVR_MEDIA_DIR", str(tmp_path / "media"))
    with TestClient(_app_for_test(tmp_path)) as client:
        r = client.get("/internal/recordings")
        assert r.status_code == 200
        assert "segments" in r.json()
        r = client.post("/internal/control/heartbeat", json={"channel_id": 1, "status": "online"})
        assert r.status_code == 200
        assert r.json()["ok"] is True
        r = client.post("/internal/control/unknown_action", json={})
        assert r.status_code == 400 and r.json()["code"] == "INVALID_PARAM"


def _app_for_test(tmp_path=None):
    """测试用 app：不启动常驻录像维护线程，避免测试间相互干扰。"""
    from media_daemon import main
    from media_daemon.service import MediaService

    kwargs = {}
    if tmp_path is not None:
        kwargs["db_path"] = str(Path(tmp_path) / "nvr.db")
    main._service = MediaService(dev_mock=True, report_heartbeat_to_db=False, **kwargs)
    return main.app


# ---------------- 高危受控动作（nvr_api.high_risk 联动） ----------------
class _FakeRecorder:
    """测试替身：模拟在录的 CopySegmentRecorder（不启动 ffmpeg）。"""

    def __init__(self):
        self.stopped = False

    def is_alive(self) -> bool:
        return True

    def stop(self) -> None:
        self.stopped = True

    def command(self):
        return []


def _service_for(tmp_path, monkeypatch):
    """构造隔离的 MediaService（临时媒体目录 + 临时 DB，不启动维护线程）。"""
    monkeypatch.setattr(config, "NVR_MEDIA_DIR", str(tmp_path / "media"))
    from media_daemon.service import MediaService

    return MediaService(db_path=str(tmp_path / "nvr.db"), dev_mock=True,
                        report_heartbeat_to_db=False)


def _mk_seg(channel_dir: Path, index: int, mtime_sec: int) -> Path:
    """按指定 mtime 造一个假分片（index_segments 以 mtime 推算分片起止时间）。"""
    p = Path(channel_dir) / f"seg_{index:04d}.mp4"
    p.write_bytes(b"fake-mp4-payload")
    os.utime(p, (mtime_sec, mtime_sec))
    return p


def test_control_record_delete_scoped_by_channel_and_time(tmp_path, monkeypatch):
    svc = _service_for(tmp_path, monkeypatch)
    now = int(time.time())
    d1, d2 = config.channel_dir(1), config.channel_dir(2)
    old1 = _mk_seg(d1, 0, now - 3600)     # 1 小时前：不在删除时段内
    recent1 = _mk_seg(d1, 1, now - 60)    # 1 分钟前：命中
    recent2 = _mk_seg(d2, 0, now - 60)    # 其他通道：不应被删

    res = svc.control("record_delete", {
        "channel_ids": [1],
        "time_range": {"start": (now - 120) * 1000, "end": now * 1000},
    })
    assert res["ok"] is True
    assert res["deleted"] == 1 and res["failed"] == 0
    assert not recent1.exists(), "命中时段的通道 1 分片应被删除"
    assert old1.exists(), "时段外分片不应被删除"
    assert recent2.exists(), "未指定通道的分片不应被删除"

    # 幂等：重复执行成功且 deleted=0
    res2 = svc.control("record_delete", {
        "channel_ids": [1],
        "time_range": {"start": (now - 120) * 1000, "end": now * 1000},
    })
    assert res2["ok"] is True and res2["deleted"] == 0


def test_control_record_delete_skips_in_progress_segment(tmp_path, monkeypatch):
    svc = _service_for(tmp_path, monkeypatch)
    now = int(time.time())
    d1 = config.channel_dir(1)
    older = _mk_seg(d1, 0, now - 300)
    newest = _mk_seg(d1, 1, now - 5)  # 在录通道的最新分片 = 正在写入的当前分片
    svc._recorders[1] = _FakeRecorder()

    res = svc.control("record_delete", {})  # 缺省=全部通道、全部时间
    assert res["ok"] is True
    assert res["deleted"] == 1 and res["skipped_active"] == 1
    assert newest.exists(), "正在写入的当前分片不得删除"
    assert not older.exists()


def test_control_storage_format_clears_segments_and_cache(tmp_path, monkeypatch):
    svc = _service_for(tmp_path, monkeypatch)
    now = int(time.time())
    d1, d2 = config.channel_dir(1), config.channel_dir(2)
    _mk_seg(d1, 0, now - 10)
    _mk_seg(d1, 1, now - 5)
    _mk_seg(d2, 0, now - 5)
    cache = config.media_root() / "_playback_cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "concat_abc.mp4").write_bytes(b"x")
    (cache / "concat_abc.txt").write_text("x", encoding="utf-8")
    fake = _FakeRecorder()
    svc._recorders[1] = fake

    res = svc.control("storage_format", {})
    assert res["ok"] is True and res["removed"] == 5 and res["failed"] == 0
    assert res["stopped_channels"] == [1] and fake.stopped is True
    assert list(config.media_root().rglob("seg_*.mp4")) == []
    assert list(cache.iterdir()) == []

    # 幂等：再次格式化成功且 removed=0
    res2 = svc.control("storage_format", {})
    assert res2["ok"] is True and res2["removed"] == 0


def test_control_set_all_off_stops_recording_and_blocks_auto_restart(tmp_path, monkeypatch):
    svc = _service_for(tmp_path, monkeypatch)
    f1, f2 = _FakeRecorder(), _FakeRecorder()
    svc._recorders[1] = f1
    svc._recorders[2] = f2
    svc.plans[1] = {"policy_type": "continuous", "status": "active"}

    res = svc.control("set_all_off", {"channel_ids": "all"})
    assert res["ok"] is True and res["stopped"] == [1, 2]
    assert f1.stopped and f2.stopped
    assert svc._recorders == {}
    assert svc._all_off is True
    # 内存计划被标记停用 → 维护线程不会再按旧计划自动重启录像
    assert svc.plans[1]["status"] == "disabled"
    assert should_record_now(svc.registry.get(1), svc.plans[1]) is False

    # 幂等：再次执行成功且 stopped 为空
    res2 = svc.control("set_all_off", {"channel_ids": "all"})
    assert res2["ok"] is True and res2["stopped"] == []


@_NEED_FFMPEG
def test_control_set_policy_sync_and_payload_tolerance(tmp_path, monkeypatch):
    svc = _service_for(tmp_path, monkeypatch)
    # 非预期 payload 形态不得抛错（容错为空 → 按缺省全部通道处理）
    assert svc.control("set_policy", {"channel_ids": "??", "policy": "not-a-dict"})["ok"] is True
    # 关闭录像：停止该通道并标记 disabled
    svc._recorders[1] = _FakeRecorder()
    res = svc.control("set_policy", {"channel_ids": [1], "policy": {"type": "off"}})
    assert res["ok"] is True and res["status"] == "disabled"
    assert svc.plans[1]["policy_type"] == "continuous"
    assert 1 not in svc._recorders
    # 定时录像：时间范围（HH:MM）保留
    res = svc.control("set_policy", {
        "channel_ids": [1],
        "policy": {"type": "scheduled", "weekdays": [1, 3],
                   "time_ranges": [{"start": "08:00", "end": "18:00"}]},
    })
    assert res["ok"] is True and res["status"] == "active"
    assert svc.plans[1]["time_ranges"] == [{"start": "08:00", "end": "18:00"}]
    assert svc.plans[1]["weekdays"] == [1, 3]


def test_control_set_rule_sync(tmp_path, monkeypatch):
    svc = _service_for(tmp_path, monkeypatch)
    res = svc.control("set_rule", {"channel_ids": [1], "rule": {"enabled": False}})
    assert res["ok"] is True and res["enabled"] is False and res["applied"] == [1]
    assert svc.event_rules[1]["enabled"] is False


def test_control_high_risk_actions_via_http(tmp_path, monkeypatch):
    """HTTP 层：3 个高危控制动作返回 200 且结构符合 nvr_api.high_risk 预期。"""
    monkeypatch.setattr(config, "NVR_MEDIA_DIR", str(tmp_path / "media"))
    with TestClient(_app_for_test(tmp_path)) as client:
        r = client.post("/internal/control/record_delete", json={})
        assert r.status_code == 200
        body = r.json()
        assert body["action"] == "record_delete" and body["ok"] is True
        assert "deleted" in body and "failed" in body

        r = client.post("/internal/control/storage_format", json={})
        assert r.status_code == 200
        body = r.json()
        assert body["action"] == "storage_format" and body["ok"] is True
        assert "removed" in body and "stopped_channels" in body

        r = client.post("/internal/control/set_all_off", json={"channel_ids": "all"})
        assert r.status_code == 200
        body = r.json()
        assert body["action"] == "set_all_off" and body["ok"] is True
        assert isinstance(body["stopped"], list)


# ---------------- DB 写锁下「心跳快速失败 + 事件循环不被阻塞」 ----------------
class _DummySource:
    def input_args(self) -> list[str]:
        return []

    @property
    def stdin_pipe(self):
        return None


class _DummyProducer:
    def __init__(self, channel_id):
        self.channel_id = channel_id

    def start(self):
        return _DummySource()

    def stop(self) -> None:
        pass


class _DummyRecorder:
    """不启动 ffmpeg 的录像器替身（只用于验证控制路径与耗时）。"""

    def __init__(self, channel_id, source):
        self.channel_id = channel_id
        self._alive = True

    def start(self) -> None:
        pass

    def is_alive(self) -> bool:
        return self._alive

    def stop(self) -> None:
        self._alive = False

    def command(self):
        return []


def _seed_channels(db_path: str, n: int = 2, status: str = "online") -> None:
    """建库并插入 n 路通道（status=offline 便于验证心跳确实写回了 DB）。"""
    import sqlite3

    from shared.db import init_db

    init_db(db_path)
    now = int(time.time() * 1000)
    con = sqlite3.connect(db_path, timeout=5.0)
    try:
        for cid in range(1, n + 1):
            con.execute(
                "INSERT INTO channels (id, name, group_name, protocol, ip, port, "
                "main_stream_url, sub_stream_url, enabled, status, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, f"{cid}号通道", "一楼", "RTSP", "127.0.0.1", 554, "", "", 1,
                 status, now, now),
            )
        con.commit()
    finally:
        con.close()


def _service_with_db(tmp_path, monkeypatch, *, heartbeat_to_db: bool = True,
                     seed_status: str = "online"):
    """带真实 SQLite 的 MediaService（ffmpeg 相关类替换为替身，避免拉起进程）。"""
    import media_daemon.service as service_mod

    monkeypatch.setattr(config, "NVR_MEDIA_DIR", str(tmp_path / "media"))
    monkeypatch.setattr(service_mod, "MockStreamProducer", _DummyProducer)
    monkeypatch.setattr(service_mod, "CopySegmentRecorder", _DummyRecorder)
    db = str(tmp_path / "nvr.db")
    _seed_channels(db, status=seed_status)
    return service_mod.MediaService(db_path=db, dev_mock=True,
                                    report_heartbeat_to_db=heartbeat_to_db)


def _hold_write_lock(db_path: str):
    """模拟 nvr_api confirm 的 `BEGIN IMMEDIATE` 写事务（持有写锁）。"""
    import sqlite3

    con = sqlite3.connect(db_path, isolation_level=None, timeout=1.0)
    con.execute("BEGIN IMMEDIATE")
    return con


def test_heartbeat_writes_db_normally_and_fast_fails_under_write_lock(tmp_path, monkeypatch):
    """常态心跳能落库；DB 被写事务占用时快速失败（不 5s 阻塞），内存状态仍在线。"""
    import sqlite3

    svc = _service_with_db(tmp_path, monkeypatch, seed_status="offline")

    # 1) 常态：无锁时心跳必须真的写回 channels（不能为快而干脆不写）
    svc.registry.heartbeat(1, "online")
    con = sqlite3.connect(svc.db_path, timeout=5.0)
    try:
        status, hb = con.execute(
            "SELECT status, last_heartbeat_at FROM channels WHERE id=1").fetchone()
    finally:
        con.close()
    assert status == "online" and hb and hb > 0

    # 2) 写锁期间：两路心跳均快速失败，总耗时远小于旧行为（2 路 × 5s = 10s）
    locker = _hold_write_lock(svc.db_path)
    try:
        t0 = time.perf_counter()
        svc.registry.heartbeat(1, "online")
        svc.registry.heartbeat(2, "online")
        elapsed = time.perf_counter() - t0
        assert elapsed < 1.0, f"写锁期间心跳阻塞 {elapsed:.2f}s（应 ≤0.3s 快速失败）"
        assert svc.registry.db_stats["failed"] >= 1
        # 内存状态照常更新 → /internal/status 仍显示在线（CI 可继续判活）
        assert svc.registry.get(1).status == "online"
        assert svc.registry.get(2).status == "online"
    finally:
        locker.execute("ROLLBACK")
        locker.close()

    # 3) 锁释放后恢复写库
    time.sleep(HeartbeatRegistry.DB_FAIL_COOLDOWN_SEC + 0.05)
    svc.registry.heartbeat(2, "online")
    con = sqlite3.connect(svc.db_path, timeout=5.0)
    try:
        assert con.execute("SELECT status FROM channels WHERE id=2").fetchone()[0] == "online"
    finally:
        con.close()


def test_control_set_policy_under_write_lock_returns_fast(tmp_path, monkeypatch):
    """复现场景：写锁 6s 期间 set_policy（启动 2 路录像）必须 <1s 返回。"""
    svc = _service_with_db(tmp_path, monkeypatch)
    locker = _hold_write_lock(svc.db_path)
    try:
        t0 = time.perf_counter()
        res = svc.control("set_policy",
                          {"channel_ids": [1, 2], "policy": {"type": "continuous"}})
        elapsed = time.perf_counter() - t0
        assert res["ok"] is True and res["applied"] == [1, 2]
        assert elapsed < 1.0, f"写锁期间 set_policy 阻塞 {elapsed:.2f}s"
        assert set(svc._recorders) == {1, 2}  # 录像照常启动（心跳失败不影响主链路）
    finally:
        locker.execute("ROLLBACK")
        locker.close()
    for cid in list(svc._recorders):
        svc.stop_recording(cid)


def test_internal_endpoints_stay_responsive_under_write_lock(tmp_path, monkeypatch):
    """HTTP 层：写锁期间 POST /internal/control/set_policy 与 /healthz、/internal/status 均 <1s。"""
    from media_daemon import main as media_main

    svc = _service_with_db(tmp_path, monkeypatch)
    monkeypatch.setattr(media_main, "_service", svc)
    locker = _hold_write_lock(svc.db_path)
    try:
        with TestClient(media_main.app) as client:
            t0 = time.perf_counter()
            r = client.post("/internal/control/set_policy",
                            json={"channel_ids": [1, 2], "policy": {"type": "continuous"}})
            dt_ctrl = time.perf_counter() - t0
            assert r.status_code == 200 and r.json()["ok"] is True
            assert dt_ctrl < 1.0, f"POST /internal/control/set_policy 阻塞 {dt_ctrl:.2f}s"

            t0 = time.perf_counter()
            hz = client.get("/healthz")
            dt_hz = time.perf_counter() - t0
            assert hz.status_code == 200 and dt_hz < 1.0

            t0 = time.perf_counter()
            st = client.get("/internal/status")
            dt_st = time.perf_counter() - t0
            assert st.status_code == 200 and dt_st < 1.0
            assert st.json()["online"] >= 2
    finally:
        locker.execute("ROLLBACK")
        locker.close()
    for cid in list(svc._recorders):
        svc.stop_recording(cid)


def test_event_loop_not_blocked_while_control_is_running(tmp_path, monkeypatch):
    """事件循环不被同步控制动作卡死：control 在线程池里等锁时，/healthz 与 /internal/status 仍先完成。"""
    import asyncio

    import httpx

    from media_daemon import main as media_main
    from media_daemon.device_access.base import HeartbeatRegistry

    svc = _service_with_db(tmp_path, monkeypatch)
    monkeypatch.setattr(media_main, "_service", svc)
    # 放大单次写库等待，制造确定性的「control 正在阻塞等锁」窗口（默认 0.3s 太快不好断言先后）
    monkeypatch.setattr(HeartbeatRegistry, "DB_TIMEOUT_SEC", 2.0)
    locker = _hold_write_lock(svc.db_path)

    async def scenario():
        transport = httpx.ASGITransport(app=media_main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://media") as ac:
            ctrl = asyncio.create_task(ac.post(
                "/internal/control/set_policy",
                json={"channel_ids": [1, 2], "policy": {"type": "continuous"}}))
            await asyncio.sleep(0.05)  # 让 control 先进入线程池并开始等锁
            hz = await ac.get("/healthz")
            hz_done = time.perf_counter()
            st = await ac.get("/internal/status")
            st_done = time.perf_counter()
            r = await ctrl
            ctrl_done = time.perf_counter()
            return r, hz, st, hz_done, st_done, ctrl_done

    try:
        r, hz, st, hz_done, st_done, ctrl_done = asyncio.run(scenario())
    finally:
        locker.execute("ROLLBACK")
        locker.close()
    for cid in list(svc._recorders):
        svc.stop_recording(cid)

    assert r.status_code == 200 and r.json()["ok"] is True
    assert hz.status_code == 200 and st.status_code == 200
    assert hz_done < ctrl_done, "事件循环被 control 卡死：/healthz 直到 control 结束才返回"
    assert st_done < ctrl_done, "事件循环被 control 卡死：/internal/status 直到 control 结束才返回"
    assert st.json()["online"] >= 2
