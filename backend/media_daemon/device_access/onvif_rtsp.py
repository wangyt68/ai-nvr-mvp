"""ONVIF Profile S 探测 + RTSP URL 构造 + 通道目录读取（FR-01 / P2）。

首发白名单仅 ONVIF Profile S + RTSP；onvif-zeep 可选，未安装时优雅降级到手工 RTSP。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

import httpx

from media_daemon.device_access.base import ChannelState

_ONVIF_PROBE = """<?xml version="1.0" encoding="UTF-8"?>
<Envelope xmlns="http://www.w3.org/2003/05/soap-envelope"
          xmlns:a="http://www.w3.org/2005/08/addressing"
          xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery">
  <Header><a:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</a:Action>
    <a:MessageID>urn:uuid:ai-nvr-probe</a:MessageID><a:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</a:To></Header>
  <Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></Body>
</Envelope>"""


def build_rtsp_url(ip: str, port: int = 554, path: str = "Streaming/Channels/101",
                   username: str = "", password: str = "") -> str:
    """按 ONVIF Profile S 常见约定构造 RTSP URL；凭据不落日志。"""
    auth = f"{username}:{password}@" if username else ""
    return f"rtsp://{auth}{ip}:{int(port)}/{path.lstrip('/')}"


def probe_onvif_profile_s(timeout: float = 2.0, xaddrs: list[str] | None = None) -> list[dict[str, Any]]:
    """WS-Discovery 探测 ONVIF Profile S 设备（可选增强，失败返回空列表，不影响主链路）。"""
    endpoints = xaddrs or ["http://239.255.255.250:3702"]
    found: list[dict[str, Any]] = []
    for ep in endpoints:
        try:
            r = httpx.post(ep, content=_ONVIF_PROBE.encode("utf-8"),
                           headers={"Content-Type": "application/soap+xml"}, timeout=timeout)
            if r.status_code < 400 and "NetworkVideoTransmitter" in r.text:
                found.append({"xaddr": ep, "profile": "S", "raw": r.text[:2000]})
        except (httpx.HTTPError, OSError):
            continue
    return found


class ChannelCatalog:
    """从 SQLite channels 表加载通道目录（只读），供心跳与录像计划使用。"""

    def __init__(self, db_path: str):
        self.db_path = db_path

    def load(self) -> list[ChannelState]:
        con = sqlite3.connect(self.db_path, timeout=5.0)
        con.row_factory = sqlite3.Row
        try:
            rows = con.execute(
                "SELECT id,name,protocol,ip,port,main_stream_url,sub_stream_url,"
                "enabled,status,last_heartbeat_at FROM channels ORDER BY id"
            ).fetchall()
            return [
                ChannelState(
                    channel_id=r["id"], name=r["name"], protocol=r["protocol"],
                    ip=r["ip"], port=r["port"],
                    main_stream_url=r["main_stream_url"], sub_stream_url=r["sub_stream_url"],
                    enabled=bool(r["enabled"]), status=r["status"],
                    last_heartbeat_at=r["last_heartbeat_at"],
                )
                for r in rows
            ]
        except sqlite3.Error:
            return []
        finally:
            con.close()

    def load_record_plans(self) -> dict[int, dict[str, Any]]:
        con = sqlite3.connect(self.db_path, timeout=5.0)
        con.row_factory = sqlite3.Row
        try:
            rows = con.execute(
                "SELECT channel_id,policy_type,weekdays_json,time_ranges_json,"
                "trigger_type,retention_days,status FROM record_plans WHERE status='active'"
            ).fetchall()
            out: dict[int, dict[str, Any]] = {}
            for r in rows:
                out[r["channel_id"]] = {
                    "policy_type": r["policy_type"],
                    "weekdays": json.loads(r["weekdays_json"]),
                    "time_ranges": json.loads(r["time_ranges_json"]),
                    "trigger_type": r["trigger_type"],
                    "retention_days": r["retention_days"],
                }
            return out
        except sqlite3.Error:
            return {}
        finally:
            con.close()
