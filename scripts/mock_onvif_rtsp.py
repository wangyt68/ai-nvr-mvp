#!/usr/bin/env python3
"""模拟 IPC 设备：单端口 RTSP/1.0 over TCP + ONVIF HTTP SOAP（开发/联调专用）。

用途
----
让 media_daemon 与 scripts/probe_onvif.py 在没有任何真实摄像头的情况下，
走完整的 RTSP + ONVIF 协议链路（而非 dev 模式的 testsrc2 合成流），
从而为 prod 严格模式的真实取流/出图复验提供可复现的本地设备。

实现
----
* 纯 Python 标准库 + 系统 ffmpeg，无需 pip 依赖。
* RTSP：OPTIONS / DESCRIBE / SETUP / PLAY / PAUSE / TEARDOWN / GET_PARAMETER，
  RTP/AVP/TCP interleaved 通道，H.264 Single NAL 与 FU-A 分包，SDP 携带
  sprop-parameter-sets，x264 每 1 秒一个 IDR 保证秒级首帧。
* ONVIF：WS-Discovery ProbeMatches + GetServices / GetCapabilities /
  GetDeviceInformation / GetProfiles / GetStreamUri / GetSystemDateAndTime。
* 默认两路：/stream1、/stream2，均源自仓库内 vtest.mp4，错峰 0s / 7s。

用法
----
  python scripts/mock_onvif_rtsp.py
  python scripts/mock_onvif_rtsp.py --rtsp-port 8554 --http-port 8080
  python scripts/mock_onvif_rtsp.py --configure-db       # 将 dev 库通道指向本机模拟 RTSP
  python scripts/mock_onvif_rtsp.py --reset-db           # 还原 --configure-db 前的 URL

注意：仅在受信任的本机/隔离网络使用，不含 RTSP/ONVIF 鉴权与 TLS，禁止直接暴露公网。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import random
import re
import shutil
import signal
import socket
import socketserver
import sqlite3
import struct
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_VTEST = ROOT / "backend" / "media_daemon" / "mock_assets" / "vtest.mp4"
DEFAULT_DB = ROOT / "backend" / "nvr.db"
BACKUP_FILE = ROOT / "data" / "mock_onvif_rtsp_backup.json"

STREAMS = {
    "/stream1": {"offset": 0, "profile": "Profile_1", "name": "西门模拟 IPC"},
    "/stream2": {"offset": 7, "profile": "Profile_2", "name": "东门模拟 IPC"},
}
MAX_RTP_PAYLOAD = 1400
RTP_PT_H264 = 96
CLOCK_RATE = 90000


# --------------------------------------------------------------------------- #
# H.264 Annex-B -> RTP (Single NAL / FU-A)
# --------------------------------------------------------------------------- #

def split_annexb(data: bytes) -> list[bytes]:
    """将 Annex-B 字节流拆成 NAL 单元（去掉起始码与尾部零字节）。"""
    return [nal for _, nal in annexb_nals_with_pos(data)]


def annexb_nals_with_pos(data: bytes) -> list[tuple[int, bytes]]:
    """返回 [(起始码偏移, NAL 字节)]，便于安全保留最后一个可能未完整的 NAL。"""
    starts: list[tuple[int, int]] = []
    i, n = 0, len(data)
    while i + 2 < n:
        if data[i] == 0 and data[i + 1] == 0:
            if data[i + 2] == 1:
                starts.append((i, 3))
                i += 3
                continue
            if i + 3 < n and data[i + 2] == 0 and data[i + 3] == 1:
                starts.append((i, 4))
                i += 4
                continue
        i += 1
    out: list[tuple[int, bytes]] = []
    for idx, (pos, sc_len) in enumerate(starts):
        begin = pos + sc_len
        end = starts[idx + 1][0] if idx + 1 < len(starts) else n
        nal = data[begin:end].rstrip(b"\x00")
        if nal:
            out.append((pos, nal))
    return out


def _first_mb_in_slice(nal: bytes) -> int:
    """解析 H.264 切片头 ue(v) first_mb_in_slice；返回 0 表示新帧的首个切片。"""
    rbsp = nal[1:8].replace(b"\x00\x00\x03", b"\x00\x00")
    bits = "".join(f"{b:08b}" for b in rbsp)
    zeros = 0
    while zeros < len(bits) and bits[zeros] == "0":
        zeros += 1
    if zeros >= len(bits):
        return 10 ** 9
    if zeros == 0:
        return 0
    if zeros + 1 + zeros > len(bits):
        return 10 ** 9
    return (1 << zeros) - 1 + int(bits[zeros + 1: 2 * zeros + 1], 2)


def group_access_units(nals: list[bytes]) -> list[list[bytes]]:
    """按切片头 first_mb_in_slice 与 NAL 类型分组为访问单元（AU）。"""
    aus: list[list[bytes]] = []
    current: list[bytes] = []
    has_vcl = False
    last_vcl_type = 0
    for nal in nals:
        nal_type = nal[0] & 0x1F
        is_vcl = nal_type in (1, 5)
        boundary = False
        if current:
            if has_vcl and not is_vcl and nal_type in (6, 7, 8, 9):
                boundary = True
            elif is_vcl and _first_mb_in_slice(nal) == 0:
                boundary = True
            elif is_vcl and last_vcl_type and nal_type != last_vcl_type:
                boundary = True
        if boundary:
            aus.append(current)
            current, has_vcl = [], False
        current.append(nal)
        if is_vcl:
            has_vcl = True
            last_vcl_type = nal_type
        elif nal_type in (6, 7, 8, 9):
            last_vcl_type = 0
    if current:
        aus.append(current)
    return aus


def rtp_header(seq: int, timestamp: int, ssrc: int, marker: bool) -> bytes:
    # RFC 3550: byte0 = V(2)|P|X|CC, byte1 = M|PT(7)
    b0 = 0x80
    b1 = (0x80 if marker else 0x00) | (RTP_PT_H264 & 0x7F)
    return struct.pack("!BBHII", b0, b1, seq & 0xFFFF, timestamp & 0xFFFFFFFF, ssrc & 0xFFFFFFFF)


def packetize_au(nals: list[bytes], seq: int, timestamp: int, ssrc: int) -> tuple[list[bytes], int]:
    """把一个 AU 编码为若干 RTP 包；返回 (包列表, 下一个 seq)。"""
    packets: list[bytes] = []
    rtp_seq = seq
    total = len(nals)
    for idx, nal in enumerate(nals):
        marker = (idx == total - 1)
        if len(nal) <= MAX_RTP_PAYLOAD:
            packets.append(rtp_header(rtp_seq, timestamp, ssrc, marker) + nal)
            rtp_seq += 1
            continue
        # FU-A 分包
        fu_indicator = (nal[0] & 0xE0) | 28
        nal_type = nal[0] & 0x1F
        body = nal[1:]
        chunk_size = MAX_RTP_PAYLOAD - 2
        chunks = [body[p:p + chunk_size] for p in range(0, len(body), chunk_size)]
        for c_idx, chunk in enumerate(chunks):
            start = 1 if c_idx == 0 else 0
            end = 1 if c_idx == len(chunks) - 1 else 0
            fu_header = (start << 7) | (end << 6) | nal_type
            is_last = marker and (c_idx == len(chunks) - 1)
            packets.append(rtp_header(rtp_seq, timestamp, ssrc, is_last)
                           + bytes([fu_indicator, fu_header]) + chunk)
            rtp_seq += 1
    return packets, rtp_seq


def ffmpeg_h264_cmd(vtest: Path, offset: int, fps: int, ffmpeg: str, *, frames: int | None = None,
                    realtime: bool = False) -> list[str]:
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error"]
    if frames is None and realtime:
        cmd += ["-re"]
    cmd += ["-stream_loop", "-1"]
    if frames is None:
        # 先快速 seek 再按 RTP 时间戳在发送侧限速，避免 -re 把 -ss 7 拖成 7 秒
        cmd += ["-ss", str(offset)]
    cmd += ["-i", str(vtest), "-an"]
    if frames is not None:
        cmd += ["-frames:v", str(frames)]
    cmd += [
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
        "-pix_fmt", "yuv420p", "-g", str(fps),
        "-x264-params", f"keyint={fps}:min-keyint={fps}:scenecut=0",
        "-f", "h264", "pipe:1",
    ]
    return cmd


def probe_sdp_params(vtest: Path, offset: int, fps: int, ffmpeg: str) -> dict[str, str]:
    """取一帧 H.264 提取 SPS/PPS，供 SDP sprop-parameter-sets 使用。"""
    cmd = ffmpeg_h264_cmd(vtest, offset, fps, ffmpeg, frames=1)
    proc = subprocess.run(cmd, capture_output=True, timeout=25)
    nals = split_annexb(proc.stdout)
    sps = next((n for n in nals if (n[0] & 0x1F) == 7), None)
    pps = next((n for n in nals if (n[0] & 0x1F) == 8), None)
    if not sps or not pps:
        raise RuntimeError(f"无法从 {vtest} 提取 SPS/PPS: {proc.stderr.decode('utf-8', 'replace')[-300:]}")
    return {
        "sps": base64.b64encode(sps).decode("ascii"),
        "pps": base64.b64encode(pps).decode("ascii"),
        "profile_level_id": sps[1:4].hex().upper(),
        "sps_nal": sps,
        "pps_nal": pps,
    }


# --------------------------------------------------------------------------- #
# RTSP over TCP
# --------------------------------------------------------------------------- #

class RTSPSession:
    def __init__(self, sid: str, path: str, sock: socket.socket, lock: threading.Lock,
                 host: str, port: int, vtest: Path, fps: int, ffmpeg: str,
                 interleaved: int, params: dict[str, str], on_close):
        self.sid = sid
        self.path = path
        self.sock = sock
        self.lock = lock
        self.base_url = f"rtsp://{host}:{port}{path}"
        self.vtest = vtest
        self.fps = fps
        self.ffmpeg = ffmpeg
        self.interleaved = interleaved
        self.params = params
        self.ssrc = random.getrandbits(32)
        self.seq = random.getrandbits(16)
        self.timestamp = 0
        self.stop_event = threading.Event()
        self.on_close = on_close
        self.proc: subprocess.Popen | None = None
        self.thread: threading.Thread | None = None

    def send_interleaved(self, packet: bytes) -> None:
        frame = b"$" + bytes([self.interleaved]) + struct.pack("!H", len(packet)) + packet
        with self.lock:
            self.sock.sendall(frame)

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, name=f"rtsp-rtp-{self.sid}", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        proc = self.proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass

    def _run(self) -> None:
        offset = STREAMS[self.path]["offset"]
        cmd = ffmpeg_h264_cmd(self.vtest, offset, self.fps, self.ffmpeg)
        try:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, bufsize=0)
        except OSError as exc:
            print(f"[mock-rtsp] ffmpeg 启动失败: {exc}", file=sys.stderr, flush=True)
            self.on_close(self.sid)
            return
        assert self.proc.stdout is not None
        step = CLOCK_RATE // max(1, self.fps)
        # 首帧前注入 SPS/PPS（独立时间戳，避免与首帧 ts=0 冲突）
        try:
            first = packetize_au([self.params["sps_nal"], self.params["pps_nal"]],
                                 self.seq, 0, self.ssrc)
            for pkt in first[0]:
                self.send_interleaved(pkt)
            self.seq = first[1]
        except OSError:
            self.stop()
            self.on_close(self.sid)
            return
        self.timestamp = step
        pending = b""
        wall_start = time.monotonic()
        au_index = 0

        def _emit(nals: list[bytes]) -> None:
            nonlocal au_index
            for au in group_access_units(nals):
                if self.stop_event.is_set():
                    return
                # 按 90kHz 时间戳节奏发送，避免无 -re 时突发投包
                deadline = wall_start + au_index / max(1, self.fps)
                while not self.stop_event.is_set():
                    remain = deadline - time.monotonic()
                    if remain <= 0:
                        break
                    self.stop_event.wait(min(remain, 0.05))
                pkts, self.seq = packetize_au(au, self.seq, self.timestamp, self.ssrc)
                for pkt in pkts:
                    self.send_interleaved(pkt)
                self.timestamp += step
                au_index += 1

        try:
            while not self.stop_event.is_set():
                chunk = self.proc.stdout.read(32768)
                if not chunk:
                    break
                data = pending + chunk
                nals_with_pos = annexb_nals_with_pos(data)
                if not nals_with_pos:
                    pending = data[-3:] if data.endswith(b"\x00\x00") else b""
                    continue
                # 最后一个 NAL 可能跨 read 边界，按精确起始码偏移保留
                last_pos, _ = nals_with_pos[-1]
                pending = data[last_pos:]
                _emit([nal for _, nal in nals_with_pos[:-1]])
            if pending and not self.stop_event.is_set():
                _emit(split_annexb(pending))
            if not self.stop_event.is_set():
                print(f"[mock-rtsp] ffmpeg stdout 提前结束 rc={self.proc.poll()} path={self.path}",
                      file=sys.stderr, flush=True)
        except (OSError, BrokenPipeError, ConnectionResetError):
            pass
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()
        finally:
            self.stop()
            self.on_close(self.sid)


class RTSPState:
    def __init__(self, host: str, rtsp_port: int, vtest: Path, fps: int, ffmpeg: str):
        self.host = host
        self.rtsp_port = rtsp_port
        self.vtest = vtest
        self.fps = fps
        self.ffmpeg = ffmpeg
        self.params: dict[str, dict[str, str]] = {}
        for path in STREAMS:
            self.params[path] = probe_sdp_params(vtest, STREAMS[path]["offset"], fps, ffmpeg)
        self.sessions: dict[str, RTSPSession] = {}
        self.lock = threading.Lock()


def _send_rtsp(sock: socket.socket, lock: threading.Lock, code: int, reason: str,
               cseq: str, extra: dict[str, str] | None = None, body: bytes = b"") -> None:
    lines = [f"RTSP/1.0 {code} {reason}", f"CSeq: {cseq}"]
    for k, v in (extra or {}).items():
        lines.append(f"{k}: {v}")
    if body:
        lines.append(f"Content-Length: {len(body)}")
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + body
    with lock:
        sock.sendall(raw)


def _sdp(state: RTSPState, path: str) -> bytes:
    p = state.params[path]
    sdp = (
        "v=0\r\n"
        f"o=- 0 0 IN IP4 {state.host}\r\n"
        f"s={STREAMS[path]['name']}\r\n"
        f"c=IN IP4 {state.host}\r\n"
        "t=0 0\r\n"
        "a=tool:ai-nvr-mock-rtsp/1.0\r\n"
        f"m=video 0 RTP/AVP {RTP_PT_H264}\r\n"
        f"a=rtpmap:{RTP_PT_H264} H264/{CLOCK_RATE}\r\n"
        f"a=fmtp:{RTP_PT_H264} profile-level-id={p['profile_level_id']}; "
        f"packetization-mode=1; sprop-parameter-sets={p['sps']},{p['pps']}\r\n"
        "a=control:trackID=0\r\n"
    )
    return sdp.encode("utf-8")


class RTSPhandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        state: RTSPState = self.server.state  # type: ignore[attr-defined]
        sock: socket.socket = self.request
        send_lock = threading.Lock()
        try:
            while True:
                raw = b""
                while b"\r\n\r\n" not in raw:
                    part = sock.recv(4096)
                    if not part:
                        return
                    raw += part
                    if len(raw) > 65536:
                        return
                head, _ = raw.split(b"\r\n\r\n", 1)
                lines = head.decode("utf-8", "replace").split("\r\n")
                method, url, _version = lines[0].split(" ", 2)
                headers: dict[str, str] = {}
                for line in lines[1:]:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        headers[k.strip().lower()] = v.strip()
                cseq = headers.get("cseq", "0")
                parsed = urlparse(url)
                path = parsed.path.rstrip("/")
                if path.endswith("/trackID=0"):
                    path = path[:-len("/trackID=0")]
                if path not in STREAMS:
                    _send_rtsp(sock, send_lock, 404, "Not Found", cseq)
                    continue
                sid = headers.get("session", "").split(";")[0].strip()
                method = method.upper()
                if method == "OPTIONS":
                    _send_rtsp(sock, send_lock, 200, "OK", cseq, {
                        "Public": "OPTIONS, DESCRIBE, SETUP, PLAY, PAUSE, TEARDOWN, GET_PARAMETER",
                    })
                elif method == "DESCRIBE":
                    body = _sdp(state, path)
                    _send_rtsp(sock, send_lock, 200, "OK", cseq, {
                        "Content-Type": "application/sdp",
                    }, body)
                elif method == "SETUP":
                    transport = headers.get("transport", "")
                    if "TCP" not in transport.upper() and "interleaved" not in transport.lower():
                        _send_rtsp(sock, send_lock, 461, "Unsupported Transport", cseq)
                        continue
                    m = re.search(r"interleaved=(\d+)(?:-(\d+))?", transport)
                    ch = int(m.group(1)) if m else 0
                    with state.lock:
                        for old_sid, old in list(state.sessions.items()):
                            if old.sock is sock:
                                old.stop()
                                state.sessions.pop(old_sid, None)
                        sid = f"{random.getrandbits(32):08x}"
                        session = RTSPSession(
                            sid=sid, path=path, sock=sock, lock=send_lock,
                            host=state.host, port=state.rtsp_port, vtest=state.vtest,
                            fps=state.fps, ffmpeg=state.ffmpeg, interleaved=ch,
                            params=state.params[path],
                            on_close=lambda s, _state=state: _state.sessions.pop(s, None),
                        )
                        state.sessions[sid] = session
                    _send_rtsp(sock, send_lock, 200, "OK", cseq, {
                        "Transport": f"RTP/AVP/TCP;unicast;interleaved={ch}-{ch + 1};"
                                     f"ssrc={session.ssrc:08X}",
                        "Session": f"{sid};timeout=60",
                    })
                elif method == "PLAY":
                    with state.lock:
                        session = state.sessions.get(sid)
                    if session is None:
                        _send_rtsp(sock, send_lock, 454, "Session Not Found", cseq)
                        continue
                    _send_rtsp(sock, send_lock, 200, "OK", cseq, {
                        "Session": f"{sid};timeout=60",
                        "Range": "npt=0.000-",
                        "RTP-Info": f"url={session.base_url}/trackID=0;seq={session.seq};rtptime=0",
                    })
                    session.start()
                elif method == "PAUSE":
                    _send_rtsp(sock, send_lock, 200, "OK", cseq, {"Session": f"{sid};timeout=60"})
                    with state.lock:
                        session = state.sessions.get(sid)
                    if session:
                        session.stop()
                elif method == "TEARDOWN":
                    _send_rtsp(sock, send_lock, 200, "OK", cseq)
                    with state.lock:
                        session = state.sessions.pop(sid, None)
                    if session:
                        session.stop()
                    return
                elif method == "GET_PARAMETER":
                    _send_rtsp(sock, send_lock, 200, "OK", cseq,
                               {"Session": f"{sid};timeout=60"} if sid else {})
                else:
                    _send_rtsp(sock, send_lock, 501, "Not Implemented", cseq)
        except (OSError, ValueError, KeyError):
            pass
        finally:
            with state.lock:
                for old_sid, old in list(state.sessions.items()):
                    if old.sock is sock:
                        old.stop()
                        state.sessions.pop(old_sid, None)


class ThreadedRTSPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], state: RTSPState):
        self.state = state
        super().__init__(server_address, RTSPhandler)


# --------------------------------------------------------------------------- #
# ONVIF HTTP SOAP
# --------------------------------------------------------------------------- #

class ONVIFState:
    def __init__(self, host: str, http_port: int, rtsp_port: int):
        self.host = host
        self.http_port = http_port
        self.rtsp_port = rtsp_port
        self.xaddr = f"http://{host}:{http_port}/onvif/device_service"


def _soap(body: str, action: str | None = None, relates_to: str | None = None) -> str:
    header = ""
    if action or relates_to:
        parts = []
        if action:
            parts.append(f'<a:Action>{action}</a:Action>')
        if relates_to:
            parts.append(f'<a:RelatesTo>{relates_to}</a:RelatesTo>')
        header = "<SOAP-ENV:Header>" + "".join(parts) + "</SOAP-ENV:Header>"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<SOAP-ENV:Envelope '
        'xmlns:SOAP-ENV="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:a="http://www.w3.org/2005/08/addressing" '
        'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
        'xmlns:dn="http://www.onvif.org/ver10/network/wsdl" '
        'xmlns:tds="http://www.onvif.org/ver10/device/wsdl" '
        'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
        'xmlns:tt="http://www.onvif.org/ver10/schema">'
        + header + "<SOAP-ENV:Body>" + body + "</SOAP-ENV:Body></SOAP-ENV:Envelope>"
    )


class ONVIFHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return  # 静默访问日志，避免刷屏

    def do_POST(self) -> None:
        state: ONVIFState = self.server.state  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(min(length, 262144)) if length else b""
        body_text = raw.decode("utf-8", "replace")
        xaddr = state.xaddr
        resp_body = ""
        action = None
        relates_to = None
        if "Probe" in body_text and "NetworkVideoTransmitter" in body_text:
            rm = re.search(r"<a:MessageID>([^<]+)</a:MessageID>", body_text)
            relates_to = rm.group(1) if rm else None
            action = "http://schemas.xmlsoap.org/ws/2005/04/discovery/ProbeMatches"
            resp_body = (
                "<d:ProbeMatches><d:ProbeMatch>"
                "<a:EndpointReference><a:Address>urn:uuid:ai-nvr-mock-ipc-0001</a:Address>"
                "</a:EndpointReference>"
                "<d:Types>dn:NetworkVideoTransmitter</d:Types>"
                "<d:Scopes>onvif://www.onvif.org/type/video_transmission "
                "onvif://www.onvif.org/Profile/S onvif://www.onvif.org/name/AI-NVR_Mock_IPC</d:Scopes>"
                f"<d:XAddrs>{xaddr}</d:XAddrs>"
                "<d:MetadataVersion>1</d:MetadataVersion>"
                "</d:ProbeMatch></d:ProbeMatches>"
            )
        elif "GetServices" in body_text:
            action = "http://www.onvif.org/ver10/device/wsdl/GetServicesResponse"
            resp_body = (
                "<tds:GetServicesResponse>"
                f'<tds:Service><tds:Namespace>http://www.onvif.org/ver10/device/wsdl</tds:Namespace>'
                f'<tds:XAddr>{xaddr}</tds:XAddr><tds:Version><tt:Major>2</tt:Major><tt:Minor>6</tt:Minor></tds:Version></tds:Service>'
                f'<tds:Service><tds:Namespace>http://www.onvif.org/ver10/media/wsdl</tds:Namespace>'
                f'<tds:XAddr>{xaddr}</tds:XAddr><tds:Version><tt:Major>2</tt:Major><tt:Minor>6</tt:Minor></tds:Version></tds:Service>'
                "</tds:GetServicesResponse>"
            )
        elif "GetCapabilities" in body_text:
            action = "http://www.onvif.org/ver10/device/wsdl/GetCapabilitiesResponse"
            resp_body = (
                "<tds:GetCapabilitiesResponse><tds:Capabilities>"
                f'<tt:Device><tt:XAddr>{xaddr}</tt:XAddr></tt:Device>'
                f'<tt:Media><tt:XAddr>{xaddr}</tt:XAddr><tt:StreamingCapabilities>'
                "<tt:RTPMulticast>false</tt:RTPMulticast><tt:RTP_TCP>true</tt:RTP_TCP>"
                "<tt:RTP_RTSP_TCP>true</tt:RTP_RTSP_TCP>"
                "</tt:StreamingCapabilities></tt:Media>"
                f'<tt:Events><tt:XAddr>{xaddr}</tt:XAddr></tt:Events>'
                "</tds:Capabilities></tds:GetCapabilitiesResponse>"
            )
        elif "GetDeviceInformation" in body_text:
            action = "http://www.onvif.org/ver10/device/wsdl/GetDeviceInformationResponse"
            resp_body = (
                "<tds:GetDeviceInformationResponse>"
                "<tds:Manufacturer>AI-NVR</tds:Manufacturer>"
                "<tds:Model>Mock-IPC-2CH</tds:Model>"
                "<tds:FirmwareVersion>1.0.0-mock</tds:FirmwareVersion>"
                "<tds:SerialNumber>MOCK-0001</tds:SerialNumber>"
                "<tds:HardwareId>MOCK-HW-768x576</tds:HardwareId>"
                "</tds:GetDeviceInformationResponse>"
            )
        elif "GetProfiles" in body_text:
            action = "http://www.onvif.org/ver10/media/wsdl/GetProfilesResponse"
            profiles = []
            for path, meta in STREAMS.items():
                token = meta["profile"]
                profiles.append(
                    f'<trt:Profiles token="{token}" fixed="true">'
                    f"<tt:Name>{path.lstrip('/')}</tt:Name>"
                    "<tt:VideoSourceConfiguration token=\"VideoSource_1\">"
                    "<tt:Name>VideoSource_1</tt:Name>"
                    "<tt:UseCount>2</tt:UseCount>"
                    "<tt:SourceToken>VideoInput_1</tt:SourceToken>"
                    "<tt:Bounds x=\"0\" y=\"0\" width=\"768\" height=\"576\"/>"
                    "</tt:VideoSourceConfiguration>"
                    "<tt:VideoEncoderConfiguration token=\"VideoEncoder_1\">"
                    "<tt:Name>VideoEncoder_1</tt:Name><tt:UseCount>2</tt:UseCount>"
                    "<tt:Encoding>H264</tt:Encoding>"
                    "<tt:Resolution><tt:Width>768</tt:Width><tt:Height>576</tt:Height></tt:Resolution>"
                    "<tt:Quality>5</tt:Quality><tt:RateControl><tt:FrameRateLimit>10</tt:FrameRateLimit>"
                    "<tt:EncodingInterval>1</tt:EncodingInterval><tt:BitrateLimit>1024</tt:BitrateLimit>"
                    "</tt:RateControl><tt:H264><tt:GovLength>10</tt:GovLength>"
                    "<tt:H264Profile>Main</tt:H264Profile></tt:H264>"
                    "<tt:SessionTimeout>PT60S</tt:SessionTimeout>"
                    "</tt:VideoEncoderConfiguration>"
                    "</trt:Profiles>"
                )
            resp_body = "<trt:GetProfilesResponse>" + "".join(profiles) + "</trt:GetProfilesResponse>"
        elif "GetStreamUri" in body_text:
            action = "http://www.onvif.org/ver10/media/wsdl/GetStreamUriResponse"
            tm = re.search(r"<(?:tt:|trt:)?ProfileToken>([^<]+)</", body_text)
            token = tm.group(1).strip() if tm else "Profile_1"
            path = next((p for p, m in STREAMS.items() if m["profile"] == token), "/stream1")
            uri = f"rtsp://{state.host}:{state.rtsp_port}/{path.lstrip('/')}"
            resp_body = (
                "<trt:GetStreamUriResponse><trt:MediaUri>"
                f"<tt:Uri>{uri}</tt:Uri><tt:InvalidAfterConnect>false</tt:InvalidAfterConnect>"
                "<tt:InvalidAfterReboot>false</tt:InvalidAfterReboot><tt:Timeout>PT60S</tt:Timeout>"
                "</trt:MediaUri></trt:GetStreamUriResponse>"
            )
        elif "GetSystemDateAndTime" in body_text:
            action = "http://www.onvif.org/ver10/device/wsdl/GetSystemDateAndTimeResponse"
            now = time.gmtime()
            resp_body = (
                "<tds:GetSystemDateAndTimeResponse><tds:SystemDateAndTime>"
                "<tt:DateTimeType>NTP</tt:DateTimeType><tt:DaylightSavings>false</tt:DaylightSavings>"
                f"<tt:UTCDateTime><tt:Time><tt:Hour>{now.tm_hour}</tt:Hour><tt:Minute>{now.tm_min}</tt:Minute>"
                f"<tt:Second>{now.tm_sec}</tt:Second></tt:Time><tt:Date><tt:Year>{now.tm_year}</tt:Year>"
                f"<tt:Month>{now.tm_mon}</tt:Month><tt:Day>{now.tm_mday}</tt:Day></tt:Date></tt:UTCDateTime>"
                "</tds:SystemDateAndTime></tds:GetSystemDateAndTimeResponse>"
            )
        else:
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        payload = _soap(resp_body, action, relates_to).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/soap+xml; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        msg = "AI-NVR mock ONVIF/RTSP device\n".encode("utf-8")
        self.send_header("Content-Length", str(len(msg)))
        self.end_headers()
        self.wfile.write(msg)


class ThreadedONVIFServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], state: ONVIFState):
        self.state = state
        super().__init__(server_address, ONVIFHandler)


# --------------------------------------------------------------------------- #
# 可选：将 dev 数据库通道指向模拟 RTSP 设备
# --------------------------------------------------------------------------- #

def configure_db(db: Path, host: str, rtsp_port: int, *, reset: bool = False) -> int:
    if reset:
        if not BACKUP_FILE.is_file():
            print("没有找到备份文件", BACKUP_FILE, file=sys.stderr)
            return 2
        backup = json.loads(BACKUP_FILE.read_text(encoding="utf-8"))
        con = sqlite3.connect(str(db))
        try:
            for row in backup["channels"]:
                con.execute(
                    "UPDATE channels SET main_stream_url=?, sub_stream_url=?, ip=?, port=? WHERE id=?",
                    (row["main_stream_url"], row["sub_stream_url"], row["ip"], row["port"], row["id"]),
                )
            con.commit()
        finally:
            con.close()
        BACKUP_FILE.unlink()
        print(f"已还原 {len(backup['channels'])} 条通道 URL（来源 {BACKUP_FILE.name}）")
        return 0
    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT id, ip, port, main_stream_url, sub_stream_url FROM channels ORDER BY id"
        ).fetchall()
        if not rows:
            print("channels 表为空", file=sys.stderr)
            return 2
        backup = {"channels": [dict(r) for r in rows]}
        BACKUP_FILE.parent.mkdir(parents=True, exist_ok=True)
        BACKUP_FILE.write_text(json.dumps(backup, ensure_ascii=False, indent=2), encoding="utf-8")
        for idx, r in enumerate(rows, start=1):
            path = f"/stream{idx}"
            url = f"rtsp://{host}:{rtsp_port}{path}"
            con.execute(
                "UPDATE channels SET main_stream_url=?, sub_stream_url=?, ip=?, port=? WHERE id=?",
                (url, url, host, rtsp_port, r["id"]),
            )
        con.commit()
        print(f"已将 {len(rows)} 条通道指向 {host}:{rtsp_port}/stream1..{len(rows)}（原值备份于 {BACKUP_FILE}）")
    finally:
        con.close()
    return 0


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #

def main() -> int:
    ap = argparse.ArgumentParser(description="模拟 RTSP + ONVIF IPC 设备（本机联调）")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--rtsp-port", type=int, default=8554)
    ap.add_argument("--http-port", type=int, default=8080)
    ap.add_argument("--vtest", type=Path, default=DEFAULT_VTEST)
    ap.add_argument("--fps", type=int, default=10)
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--configure-db", action="store_true", help="将 channels 表 URL 指向本模拟 RTSP 服务")
    ap.add_argument("--reset-db", action="store_true", help="还原 --configure-db 前的 channels 表 URL")
    args = ap.parse_args()

    if args.configure_db or args.reset_db:
        return configure_db(args.db, args.host, args.rtsp_port, reset=args.reset_db)

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        print("错误：系统 PATH 中未找到 ffmpeg", file=sys.stderr)
        return 2
    if not args.vtest.is_file():
        print(f"错误：模拟视频不存在 {args.vtest}", file=sys.stderr)
        return 2

    rtsp_state = RTSPState(args.host, args.rtsp_port, args.vtest, args.fps, ffmpeg)
    onvif_state = ONVIFState(args.host, args.http_port, args.rtsp_port)
    try:
        rtsp_srv = ThreadedRTSPServer((args.host, args.rtsp_port), rtsp_state)
        onvif_srv = ThreadedONVIFServer((args.host, args.http_port), onvif_state)
    except OSError as exc:
        print(f"错误：端口绑定失败 {exc}", file=sys.stderr)
        return 2

    print(f"RTSP   : rtsp://{args.host}:{args.rtsp_port}/stream1 , /stream2  (TCP interleaved, H.264 {args.fps}fps)",
          flush=True)
    print(f"ONVIF  : {onvif_state.xaddr}", flush=True)
    print(f"XAddr  : {onvif_state.xaddr}", flush=True)
    print(f"Source : {args.vtest}", flush=True)
    print("按 Ctrl+C 停止", flush=True)

    stop = threading.Event()

    def _signal(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGINT, _signal)
    signal.signal(signal.SIGTERM, _signal)
    t_rtsp = threading.Thread(target=rtsp_srv.serve_forever, daemon=True)
    t_onvif = threading.Thread(target=onvif_srv.serve_forever, daemon=True)
    t_rtsp.start()
    t_onvif.start()
    try:
        while not stop.wait(0.5):
            pass
    finally:
        with rtsp_state.lock:
            for s in list(rtsp_state.sessions.values()):
                s.stop()
        rtsp_srv.shutdown()
        rtsp_srv.server_close()
        onvif_srv.shutdown()
        onvif_srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
