"""media_daemon 运行时服务：编排设备源、copy 录像、心跳、事件采集。

完全不 import ai_agent；所有录像决策仅依据 channels/record_plans 与设备状态。
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

from media_daemon import config
from media_daemon.device_access import (
    ChannelCatalog, ChannelState, HeartbeatRegistry, MockStreamProducer,
)
from media_daemon.event_collector import emit_event, query_events
from media_daemon.recorder import (
    CopySegmentRecorder, enforce_retention, index_segments, should_record_now, storage_status,
)
from media_daemon.recorder.plan import parse_hhmm

log = logging.getLogger("media_daemon.service")


class _RtspDeviceSource:
    """真实 IPC 主码流 RTSP 源（无需外部喂流进程）。"""

    def __init__(self, url: str):
        self.url = url

    def input_args(self) -> list[str]:
        return ["-rtsp_transport", "tcp", "-i", self.url]

    @property
    def stdin_pipe(self):
        return None


class MediaService:
    def __init__(self, *, db_path: str | None = None, dev_mock: bool | None = None,
                 report_heartbeat_to_db: bool = True):
        self.db_path = db_path or config.NVR_DB
        self.dev_mock = (config.NVR_ENV == "dev") if dev_mock is None else dev_mock
        self.registry = HeartbeatRegistry(self.db_path, report_to_db=report_heartbeat_to_db)
        self._producers: dict[int, MockStreamProducer] = {}
        self._recorders: dict[int, CopySegmentRecorder] = {}
        self._lock = threading.Lock()
        self._maintenance_stop = threading.Event()
        self._maintenance_thread: threading.Thread | None = None
        # 「关闭全部录像」后置位：维护线程不再按旧计划自动重启录像，直至显式恢复
        self._all_off = False
        self.plans: dict[int, dict[str, Any]] = {}
        self.event_rules: dict[int, dict[str, Any]] = {}
        self.reload_channels()

    # ---------- 通道目录 ----------
    def reload_channels(self) -> list[ChannelState]:
        catalog = ChannelCatalog(self.db_path)
        states = catalog.load()
        self.plans = catalog.load_record_plans()
        self._all_off = False  # 重新加载配置即恢复按计划录像
        if states:
            for st in states:
                self.registry.upsert(st)
        elif self.dev_mock:
            # dev 无 DB 通道时提供 1 路模拟源，保证闭环可跑通
            st = ChannelState(
                channel_id=1, name="1号通道(模拟源)", protocol="RTSP",
                ip="127.0.0.1", port=554, status="online", enabled=True,
            )
            self.registry.upsert(st)
        return self.registry.all()

    def _use_mock(self, channel: ChannelState) -> bool:
        return self.dev_mock or not channel.main_stream_url

    # ---------- 录像生命周期 ----------
    def start_recording(self, channel_id: int) -> bool:
        with self._lock:
            st = self.registry.get(int(channel_id))
            if st is None:
                return False
            if int(channel_id) in self._recorders and self._recorders[int(channel_id)].is_alive():
                return True
            self._all_off = False  # 显式启动录像即解除「全部关闭」态
            if not self._use_mock(st):
                source = _RtspDeviceSource(st.main_stream_url)
                self._producers.pop(int(channel_id), None)
            else:
                producer = MockStreamProducer(int(channel_id))
                source = producer.start()
                self._producers[int(channel_id)] = producer
            recorder = CopySegmentRecorder(int(channel_id), source)
            recorder.start()
            self._recorders[int(channel_id)] = recorder
            st.recording = True
        # 心跳上报放在锁外：DB 忙时 ≤0.3s 快速失败，不长时间持有 _lock 阻塞其它控制动作
        self.registry.heartbeat(int(channel_id), "online")
        return True

    def stop_recording(self, channel_id: int) -> bool:
        with self._lock:
            cid = int(channel_id)
            rec = self._recorders.pop(cid, None)
            if rec:
                rec.stop()
            prod = self._producers.pop(cid, None)
            if prod:
                prod.stop()
            st = self.registry.get(cid)
            if st:
                st.recording = False
            return rec is not None

    def start_all(self) -> None:
        for st in self.registry.all():
            if should_record_now(st, self.plans.get(st.channel_id)):
                try:
                    self.start_recording(st.channel_id)
                except Exception as exc:  # 单路失败不影响其他通道
                    log.warning("start_recording channel=%s failed: %s", st.channel_id, exc)
        self.start_maintenance()

    def stop_all(self) -> None:
        self.stop_maintenance()
        for cid in list(self._recorders):
            try:
                self.stop_recording(cid)
            except Exception as exc:
                log.warning("stop_recording channel=%s failed: %s", cid, exc)

    def start_maintenance(self, interval_sec: float = 10.0) -> None:
        if self._maintenance_thread and self._maintenance_thread.is_alive():
            return
        self._maintenance_stop.clear()

        def _loop():
            while not self._maintenance_stop.wait(interval_sec):
                try:
                    removed = enforce_retention()
                    if removed:
                        log.info("retention removed %d segments", len(removed))
                    if self._all_off:
                        continue  # 已「关闭全部录像」：不按旧计划自动重启
                    for st in self.registry.all():
                        should = should_record_now(st, self.plans.get(st.channel_id))
                        alive = st.channel_id in self._recorders and self._recorders[st.channel_id].is_alive()
                        if should and not alive:
                            self.start_recording(st.channel_id)
                        elif not should and alive:
                            self.stop_recording(st.channel_id)
                except Exception as exc:
                    log.warning("maintenance tick failed: %s", exc)

        self._maintenance_thread = threading.Thread(
            target=_loop, daemon=True, name="media-maintenance"
        )
        self._maintenance_thread.start()

    def stop_maintenance(self) -> None:
        self._maintenance_stop.set()
        if self._maintenance_thread and self._maintenance_thread.is_alive():
            self._maintenance_thread.join(timeout=2)

    # ---------- 内部查询 ----------
    def status(self) -> dict[str, Any]:
        summary = self.registry.summary()
        for ch in summary["channels"]:
            rec = self._recorders.get(ch["id"])
            ch["recording"] = bool(rec and rec.is_alive())
        return summary

    def storage(self) -> dict[str, Any]:
        active = sum(1 for r in self._recorders.values() if r.is_alive())
        return storage_status(active_channels=max(1, active))

    def recordings(self, channel_id: int | None = None, start: int | None = None,
                   end: int | None = None) -> dict[str, Any]:
        segs = index_segments(channel_id=channel_id, start=start, end=end)
        return {"segments": [s.to_dict() for s in segs], "total": len(segs)}

    def events(self, start: int | None = None, end: int | None = None,
               channel_ids: list[int] | None = None) -> dict[str, Any]:
        return query_events(self.db_path, start=start, end=end, channel_ids=channel_ids)

    def control(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        cid = payload.get("channel_id")
        if action == "start_record":
            ok = self.start_recording(int(cid)) if cid is not None else (self.start_all() or True)
            return {"action": action, "ok": bool(ok), "channel_id": cid}
        if action == "stop_record":
            ok = self.stop_recording(int(cid)) if cid is not None else (self.stop_all() or True)
            return {"action": action, "ok": bool(ok), "channel_id": cid}
        if action == "heartbeat":
            status = payload.get("status", "online")
            st = self.registry.heartbeat(int(cid), status) if cid is not None else None
            return {"action": action, "ok": st is not None, "channel": st.to_dict() if st else None}
        if action == "emit_event":
            eid = emit_event(
                self.db_path, int(cid), str(payload.get("type", "motion_detection")),
                severity=str(payload.get("severity", "info")),
                description=str(payload.get("description", "模拟事件")),
            )
            return {"action": action, "ok": eid is not None, "event_id": eid}
        if action == "reload_channels":
            states = self.reload_channels()
            return {"action": action, "ok": True, "count": len(states)}
        if action == "cleanup":
            removed = enforce_retention(max_gb=payload.get("max_gb"))
            return {"action": action, "ok": True, "removed_count": len(removed)}
        # ---- 高危受控动作（仅供 nvr_api.high_risk 在「管理员+二次确认+dry-run」后调用）----
        if action == "record_delete":
            return self._control_record_delete(payload)
        if action == "storage_format":
            return self._control_storage_format(payload)
        if action == "set_all_off":
            return self._control_set_all_off(payload)
        # ---- 配置同步（GUI 写库后尽力同步 media_daemon 生效，不影响 DB 结果）----
        if action == "set_policy":
            return self._control_set_policy(payload)
        if action == "set_rule":
            return self._control_set_rule(payload)
        return {"action": action, "ok": False, "reason": "UNKNOWN_ACTION"}

    # ---------- 高危控制动作 ----------
    @staticmethod
    def _as_int(value: Any) -> int | None:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @classmethod
    def _payload_channel_ids(cls, raw: Any) -> set[int] | None:
        """解析 channel_ids：None/"all"/空 → None（全部通道）；其余转成正整数集合。"""
        if raw is None:
            return None
        if isinstance(raw, str):
            s = raw.strip().lower()
            if s in ("", "all"):
                return None
            return {int(s)} if s.isdigit() else None
        if isinstance(raw, (list, tuple, set)):
            ids = {int(x) for x in raw if str(x).strip().lstrip("-").isdigit()}
            return ids or None
        v = cls._as_int(raw)
        return {v} if v and v > 0 else None

    @staticmethod
    def _payload_time_range(payload: dict[str, Any]) -> tuple[int | None, int | None]:
        tr = payload.get("time_range")
        if not isinstance(tr, dict):
            return None, None
        start, end = tr.get("start"), tr.get("end")
        try:
            start = int(start) if start is not None else None
        except (TypeError, ValueError):
            start = None
        try:
            end = int(end) if end is not None else None
        except (TypeError, ValueError):
            end = None
        if start is not None and start < 0:
            start = None
        if end is not None and end < 0:
            end = None
        return start, end

    def _active_segment_paths(self) -> set[str]:
        """正在写入的当前分片（每个在录通道的最新分片）：删除时跳过，避免破坏写句柄。"""
        active: set[str] = set()
        for cid, rec in list(self._recorders.items()):
            alive = getattr(rec, "is_alive", None)
            if not (callable(alive) and alive()):
                continue
            try:
                files = sorted(config.channel_dir(cid).glob("seg_*.mp4"),
                               key=lambda p: p.stat().st_mtime)
            except OSError:
                continue
            if files:
                active.add(str(files[-1]))
        return active

    def _control_record_delete(self, payload: dict[str, Any]) -> dict[str, Any]:
        """删除指定通道/时间段录像分片（幂等；跳过正在写入的当前分片）。"""
        cids = self._payload_channel_ids(payload.get("channel_ids"))
        start, end = self._payload_time_range(payload)
        segments = index_segments(start=start, end=end)
        if cids is not None:
            segments = [s for s in segments if s.channel_id in cids]
        active = self._active_segment_paths()
        deleted = failed = skipped = 0
        for seg in segments:
            if seg.path in active:
                skipped += 1
                continue
            try:
                Path(seg.path).unlink()
                deleted += 1
            except FileNotFoundError:
                continue  # 并发已删：视为幂等成功
            except OSError:
                failed += 1
        return {
            "action": "record_delete", "ok": True,
            "deleted": deleted, "failed": failed, "skipped_active": skipped,
            "channel_ids": sorted(cids) if cids else "all",
            "time_range": {"start": start, "end": end},
        }

    def _control_storage_format(self, payload: dict[str, Any]) -> dict[str, Any]:
        """清空媒体目录全部分片与回放缓存（幂等）；先停录避免句柄占用。"""
        stopped: list[int] = []
        for cid in list(self._recorders):
            if self.stop_recording(cid):
                stopped.append(cid)
        root = config.media_root()
        removed = failed = 0
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name)
        except OSError:
            entries = []
        for d in entries:
            if not (d.is_dir() and d.name.startswith("ch_")):
                continue
            for f in sorted(d.glob("seg_*.mp4")):
                try:
                    f.unlink()
                    removed += 1
                except FileNotFoundError:
                    continue
                except OSError:
                    failed += 1
        cache = root / "_playback_cache"
        if cache.is_dir():
            for f in sorted(cache.iterdir(), key=lambda p: p.name):
                if f.is_file():
                    try:
                        f.unlink()
                        removed += 1
                    except FileNotFoundError:
                        continue
                    except OSError:
                        failed += 1
        return {
            "action": "storage_format", "ok": True,
            "removed": removed, "failed": failed,
            "stopped_channels": sorted(stopped),
        }

    def _control_set_all_off(self, payload: dict[str, Any]) -> dict[str, Any]:
        """关闭全部录像：停止全部在录通道并置「全部关闭」态（幂等）。"""
        stopped: list[int] = []
        for cid in list(self._recorders):
            if self.stop_recording(cid):
                stopped.append(cid)
        self._all_off = True
        # 内存计划标记停用，防止维护线程按旧计划自动重启（DB 侧由 nvr_api 落库）
        for plan in self.plans.values():
            if isinstance(plan, dict):
                plan["status"] = "disabled"
        return {"action": "set_all_off", "ok": True, "stopped": sorted(stopped)}

    # ---------- 配置同步 ----------
    @staticmethod
    def _normalize_time_ranges(raw: Any) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        if isinstance(raw, list):
            for r in raw:
                if not isinstance(r, dict):
                    continue
                s, e = r.get("start"), r.get("end")
                if s is None or e is None:
                    continue
                try:
                    parse_hhmm(str(s))
                    parse_hhmm(str(e))
                except (ValueError, TypeError):
                    continue
                out.append({"start": str(s), "end": str(e)})
        return out or [{"start": "00:00", "end": "23:59"}]

    def _control_set_policy(self, payload: dict[str, Any]) -> dict[str, Any]:
        """同步录像策略到内存计划并立即生效（continuous/scheduled 开录，off/motion 停录）。"""
        policy = payload.get("policy") or payload.get("payload")
        if not isinstance(policy, dict):
            policy = {}
        cids = self._payload_channel_ids(payload.get("channel_ids"))
        targets = self._resolve_channels(cids)
        ptype = str(policy.get("type") or "continuous")
        mapped = {"continuous": "continuous", "scheduled": "scheduled",
                  "event": "motion", "motion": "motion", "off": "continuous"}.get(ptype, "continuous")
        status = "disabled" if ptype == "off" else "active"
        weekdays = [int(w) for w in (policy.get("weekdays") or [1, 2, 3, 4, 5, 6, 7])
                    if str(w).isdigit() and 1 <= int(w) <= 7] or [1, 2, 3, 4, 5, 6, 7]
        plan = {
            "policy_type": mapped,
            "weekdays": weekdays,
            "time_ranges": self._normalize_time_ranges(policy.get("time_ranges")),
            "trigger_type": "motion" if mapped == "motion" else "none",
            "retention_days": int(policy.get("retention_days") or 30),
            "status": status,
        }
        applied: list[int] = []
        for cid in targets:
            self.plans[cid] = dict(plan)
            st = self.registry.get(cid)
            if st is None:
                continue
            if should_record_now(st, self.plans[cid]):
                self.start_recording(cid)
            else:
                self.stop_recording(cid)
            applied.append(cid)
        return {"action": "set_policy", "ok": True, "policy_type": mapped,
                "status": status, "applied": sorted(applied)}

    def _control_set_rule(self, payload: dict[str, Any]) -> dict[str, Any]:
        """同步布防规则到内存（MVP media_daemon 不做告警分析，仅记录并返回生效标记）。"""
        rule = payload.get("rule") or payload.get("payload")
        if not isinstance(rule, dict):
            rule = {}
        cids = self._resolve_channels(self._payload_channel_ids(payload.get("channel_ids")))
        stored = {
            "enabled": bool(rule.get("enabled", True)),
            "weekdays": [int(w) for w in (rule.get("weekdays") or [1, 2, 3, 4, 5, 6, 7])
                         if str(w).isdigit() and 1 <= int(w) <= 7] or [1, 2, 3, 4, 5, 6, 7],
            "time_ranges": self._normalize_time_ranges(rule.get("time_ranges")),
        }
        for cid in cids:
            self.event_rules[cid] = dict(stored)
        return {"action": "set_rule", "ok": True, "enabled": stored["enabled"],
                "applied": sorted(cids)}

    def _resolve_channels(self, cids: set[int] | None) -> list[int]:
        if cids:
            return sorted(cids)
        return [st.channel_id for st in self.registry.all()]
