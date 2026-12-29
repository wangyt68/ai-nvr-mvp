"""ai_agent：AI 编排独立进程（端口 8002）。

★ 架构铁律（MVP-02 §2.1 / §7.1）：
  - 独立 systemd Unit、低优先级资源配额（Nice=10、CPUWeight=100、MemoryMax=1G 目标）；
  - 绝不直连 SQLite / 设备 / FFmpeg / 媒体目录；
  - 所有写操作只能经 tool_client HTTP 调 nvr_api.tool_gateway，静态风险取自 shared.TOOL_REGISTRY。
"""
