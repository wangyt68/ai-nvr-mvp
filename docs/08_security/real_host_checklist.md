# 真实主机与真实摄像头上线前复验清单

> 对应 `docs/08_security/security_audit_and_release_gate.md` §6.2 的 **A 组 7 条** 与 **C 组第 13 条**。
> 本机 Windows + Git Bash 无法执行 `systemctl` / `systemd-analyze` / `useradd`，这些项**尚未闭环**，不得据此宣称生产已放行。
> 用途：在真实 Linux + systemd 主机与真实 RTSP/ONVIF 摄像头环境逐条执行、记录输出，全部通过后再做生产上线决策。
> **开源使用与生产上线是两件事**：无真实设备时，`bash scripts/demo.sh` + `python scripts/demo_probe.py` + `scripts/seed_benchmark_events.py` 已覆盖协议链、写侧安全闭环、证据包哈希与公开基准，可正常本地体验、开发与贡献；本清单只约束「生产部署」这一步。

## A 组：真实 Linux + systemd 主机（7 条）

| # | 复验命令 / 动作 | 通过判据 | 结果 / 日期 / 执行人 |
|---|---|---|---|
| A1 | `sudo bash deploy/install-systemd.sh`；`stat -c '%a %U:%G' /var/lib/ai-nvr/.jwt_secret`；`getent group ai-nvr`；`namei -l /var/lib/ai-nvr/.jwt_secret` | EXIT=0；密钥 `640 root:ai-nvr`；`ai-nvr` 组无额外成员；父目录 `750 ai-nvr:ai-nvr`、other 无 `x` | 待填 |
| A2 | `systemctl show ai-nvr-api -p ProtectSystem -p ReadWritePaths -p ReadOnlyPaths`；`systemd-analyze security ai-nvr-api.service` | `ProtectSystem=strict` 生效；`/var/lib/ai-nvr` 根与 `/opt/ai-nvr` 均未进入 `ReadWritePaths` | 待填 |
| A3 | 在服务实际沙箱内确认 `ai-nvr` 进程无法写 `/var/lib/ai-nvr/.jwt_secret` 及父目录 | 写入被拒绝（640 下服务非 owner、仅组读；`ProtectSystem=strict` 只读挂载为第二层保护） | 待填 |
| A4 | `systemctl start ai-nvr.target` 后 `POST /api/system/bootstrap`、`POST /api/auth/login` | 均 200，首次签发 JWT 无 PermissionError | 待填 |
| A5 | 清空 `NVR_GATEWAY_SERVICE_TOKEN` 后重启三进程，`journalctl -u ai-nvr-api` | 三进程以明确日志 fail-fast，日志含 `NVR_GATEWAY_SERVICE_TOKEN` 配置指引，非静默 401 | 待填 |
| A6 | 比对三份 unit 的 `NVR_GATEWAY_SERVICE_TOKEN` / `NVR_MEDIA_SIGN_KEY`；`POST /api/agent/chat` 触发受控工具 | 三值一致；工具调用成功、无静默 401 | 待填 |
| A7 | `ss -ltnp`；从非本机网卡访问 8001/8002；核对 `NVR_CORS_ORIGINS` | 8001/8002 仅监听 `127.0.0.1`；外部网卡访问失败；CORS 来源收敛 | 待填 |

## C 组：真实硬件摄像头（第 13 条）

| # | 复验动作 | 通过判据 | 结果 / 日期 / 执行人 |
|---|---|---|---|
| C13 | 接入真实 ONVIF/RTSP 摄像头；以 `NVR_ENV=prod` + `NVR_MEDIA_SIGN_STRICT=1` + 独立三密钥启动；`POST /api/preview/url` 拉取两路签名 FLV，`ffmpeg` 解码 | 鉴权 200；首包 `FLV\x01`；`ffmpeg` 解码 rc=0；覆盖厂商鉴权、非 10fps/非 Baseline 码流与网络抖动 | 待填 |

## 与本机已闭环项的边界

- 本机已闭环：dev + 显式 `NVR_MEDIA_SIGN_STRICT=1` 与 `NVR_ENV=prod` 隔离端口的签名/令牌矩阵（H1=200，H2~H9=401）、`git add -A -n` 无密钥入库、以及 `scripts/mock_onvif_rtsp.py`（真实 RTSP/1.0 + ONVIF SOAP 协议模拟设备）在 prod 严格模式下的出图。
- 模拟设备证明的是**协议与签名链路本身正确**，不等同于真实硬件摄像头与真实 systemd 主机实装；上表未全部通过前，门禁结论保持「有条件放行」。
