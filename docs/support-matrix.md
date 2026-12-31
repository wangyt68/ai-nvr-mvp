# 设备与协议支持矩阵

> 口径：**矩阵内可写、矩阵外只读**。任何写能力必须先通过「读得到当前态 → 生成字段级 diff → 快照可回滚 → 审计可验链」四道门禁；读不到当前态即拒绝开放写。
> 本矩阵随实机复验持续更新；欢迎按 `CONTRIBUTING.md` 提交带命令与输出的实机证据。
> **无真实设备也能完整使用与贡献**：模拟 RTSP/ONVIF IPC（`mock_onvif_rtsp.py`）+ 合成标注基准集（`seed_benchmark_events.py`）可复现协议链、写侧安全闭环、证据包哈希与三项公开指标；真实设备仅影响生产上线签字与厂商适配器的实机确认。

| 类别 / 协议 | 目录与预览 | 事件与检索 | 配置写（受控） | 验证状态 |
|---|---|---|---|---|
| `vtest.mp4` 循环模拟源（dev） | ● HTTP-FLV 签名出图 | ◐ 模拟移动侦测事件 | ● 通道改名/录像策略/布防规则（diff + 撤销） | **已实测**：309 passed、32 E2E、浏览器 1600×900；`/api/evidence/*` 只读接口已挂载 |
| `scripts/mock_onvif_rtsp.py`（真实 RTSP/1.0 + ONVIF SOAP 双路 IPC） | ● prod 严格模式签名 FLV 出图 | ◐ 模拟事件 | ● 同上（经 Tool Gateway） | **已实测**：两路 ffprobe `h264,768,576,10/1`，prod+严格签名 3 次连续出图 rc=0 |
| 通用 ONVIF Profile S/T 真实设备 | ◐ `probe_onvif.py discover/check` 已实现，待多型号实机 | ○ 未实机 | ○ 未适配 | 待复验（见 `real_host_checklist.md` C13） |
| 通用 RTSP 真实摄像头 | ◐ RTSP 接入与 `-c copy` 录像已实现 | ○ 未实机 | ○ 不适用 | 待实机复验 |
| GB28181 国标存量 NVR（P1 最小契约） | ○ 仅 `normalize_playback` 元数据契约 | ● `normalize_catalog` / `normalize_notify` → `events_v2` | ○ 只开放 `propose_change` 提案，不下发 | **代码与单测已通过**；真实国标 SIP/级联由外部网关提供，实机未验证 |
| 海康 ISAPI / 大华 CGI / 宇视 SDK / 华为 SDK / 萤石开放平台 | ○ 未适配 | ○ 未适配 | ○ 未适配 | 待社区适配器（统一走 `Event/Device Adapter` 契约） |
| 无开放接口的老设备 | ◐ 若支持 RTSP 则只读预览 | ○ 仅人工导入 | ○ **明确不支持**，只输出变更提案清单 | 不硬凑写能力 |

## 图例

- ● 已实现并实测 / 已实现且有单测
- ◐ 部分实现或仅有契约、待实机复验
- ○ 未实现或未开放

## 能力分级与硬门禁

1. **原生开放 API**：厂商提供可读可写的开放接口 → 适配器直写，护栏全流程（静态风险、签名 diff、快照撤销、HMAC 审计）生效。
2. **只读 / 提案**：设备只能读或写接口不开放 → 只提供 `propose_change`，输出签名差异与人工执行清单，**不自动下发**。
3. **不支持**：无开放接口 → 在矩阵中明确标 ○，并说明原因，避免包装假能力（参考 Frigate issue #25030 的反面案例）。

## 上线前未闭环项

真实 Linux + systemd 主机 7 条与真实硬件摄像头 1 条见 [`08_security/real_host_checklist.md`](08_security/real_host_checklist.md)；门禁结论维持「有条件放行」。
