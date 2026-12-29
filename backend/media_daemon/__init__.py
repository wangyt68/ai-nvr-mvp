"""media_daemon：录像主链路独立进程（端口 8001）。

★ 架构铁律（MVP-02 §2.1 / FR-07 / M3）：
  - 本进程独立运行、最高资源优先级，绝不 import ai_agent，绝不依赖任何 AI 组件。
  - AI 崩溃 / 超时 / 模型加载失败时，本进程录像、预览、设备心跳零影响。
  - systemd 资源配额参考（由主理人统一在 project/backend/systemd/nvr-media.service 落盘，
    本模块不创建/修改 systemd/ 目录）：
      CPUWeight=800, IOWeight=800, Nice=-5, ionice -c1, MemoryMax 视 P1 拍板
"""
