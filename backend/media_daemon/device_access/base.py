"""设备源抽象与通道心跳状态（FR-01 / FR-02）。

DeviceSource 屏蔽「真实 IPC 主码流 RTSP」与「dev 模拟 ffmpeg 流」的差异：
recorder 只依赖 DeviceSource.input_args()，始终以 -c copy 转封装，绝不重编码。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from shared.utils import now_ms


@dataclass
class ChannelState:
    channel_id: int
    name: str = ""
    protocol: str = "RTSP"
    ip: str = ""
    port: int = 554
    main_stream_url: str = ""
    sub_stream_url: str = ""
    enabled: bool = True
    status: str = "offline"  # online / offline
    last_heartbeat_at: int | None = None
    recording: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.channel_id,
            "channel_id": self.channel_id,
            "name": self.name,
            "protocol": self.protocol,
            "ip": self.ip,
            "port": self.port,
            "status": self.status,
            "enabled": self.enabled,
            "last_heartbeat_at": self.last_heartbeat_at,
            "recording": self.recording,
        }


class DeviceSource(ABC):
    """拉流源接口：返回 ffmpeg -i 之前的输入参数列表。

    真实源：["-rtsp_transport", "tcp", "-i", "rtsp://..."]
    模拟源：["-f", "mpegts", "-i", "pipe:0"]（由 MockStreamProducer 供流）
    """

    @abstractmethod
    def input_args(self) -> list[str]:
        ...

    @property
    def stdin_pipe(self):
        """若源需要外部进程喂流（模拟源），返回其 stdout 作为 recorder 的 stdin；否则 None。"""
        return None


class HeartbeatRegistry:
    """进程内通道状态表 + 可选 DB 心跳上报（写 channels.status / last_heartbeat_at）。

    media_daemon 对 channels 表仅有心跳字段写权限，不触碰 AI 域表。

    ★ 心跳写库原则（架构铁律：心跳上报/DB 忙绝不能影响录像主链路）：
      - 连接超时 0.3s（不是 5s）+ `PRAGMA busy_timeout=300`，只执行一条 UPDATE；
      - 不重复设置 `journal_mode=WAL`（该模式已持久化在库文件上，每次设会额外取锁）；
      - 失败后 1s 冷却窗口内直接跳过写库（内存状态仍然更新 → /internal/status 照常显示在线），
        因此连续多路心跳的总阻塞上限 ≈ 一次 0.3s，而非 路数 × 5s。
    """

    #: 单次心跳写库的最长等待（秒）
    DB_TIMEOUT_SEC = 0.3
    #: 写库失败后的冷却时间（秒），冷却期内跳过 DB 写，仅更新内存状态
    DB_FAIL_COOLDOWN_SEC = 1.0

    def __init__(self, db_path: str | None = None, report_to_db: bool = True):
        self._states: dict[int, ChannelState] = {}
        self.db_path = db_path
        self.report_to_db = report_to_db
        # 观测用：累计成功/失败/冷却跳过次数（不参与业务逻辑）
        self.db_stats: dict[str, int] = {"ok": 0, "failed": 0, "skipped": 0}
        self._db_backoff_until = 0.0

    def upsert(self, state: ChannelState) -> ChannelState:
        self._states[state.channel_id] = state
        return state

    def get(self, channel_id: int) -> ChannelState | None:
        return self._states.get(int(channel_id))

    def all(self) -> list[ChannelState]:
        return sorted(self._states.values(), key=lambda s: s.channel_id)

    def heartbeat(self, channel_id: int, status: str = "online") -> ChannelState | None:
        st = self._states.get(int(channel_id))
        if st is None:
            return None
        st.status = status
        st.last_heartbeat_at = now_ms()
        if self.report_to_db and self.db_path:
            self._report_db(st)
        return st

    def _report_db(self, st: ChannelState) -> None:
        """把心跳写入 channels（短超时 + 冷却，DB 忙时快速失败）。

        异常一律吞掉：心跳上报失败不得影响录像主链路（架构铁律）。
        """
        import sqlite3
        import time

        now = time.monotonic()
        if now < self._db_backoff_until:
            self.db_stats["skipped"] += 1
            return
        try:
            con = sqlite3.connect(self.db_path, timeout=self.DB_TIMEOUT_SEC)
            try:
                # 只设连接级、零锁开销的 PRAGMA；journal_mode 已持久化为 WAL，不再每次设置
                con.execute(f"PRAGMA busy_timeout = {int(self.DB_TIMEOUT_SEC * 1000)}")
                cur = con.execute(
                    "UPDATE channels SET status=?, last_heartbeat_at=? WHERE id=?",
                    (st.status, st.last_heartbeat_at, st.channel_id),
                )
                if cur.rowcount:
                    con.commit()
                self.db_stats["ok"] += 1
            finally:
                con.close()
        except (sqlite3.Error, OSError):
            # DB 被写事务占用（database is locked）等：进入冷却窗口，后续心跳直接跳过写库
            self.db_stats["failed"] += 1
            self._db_backoff_until = now + self.DB_FAIL_COOLDOWN_SEC

    def summary(self) -> dict[str, Any]:
        states = self.all()
        online = sum(1 for s in states if s.status == "online")
        return {
            "total": len(states),
            "online": online,
            "offline": len(states) - online,
            "channels": [s.to_dict() for s in states],
        }
