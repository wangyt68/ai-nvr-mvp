"""设备接入：ONVIF Profile S + RTSP 抽象、模拟测试源、通道心跳状态上报。"""
from .base import ChannelState, DeviceSource, HeartbeatRegistry
from .mock_source import MockStreamProducer
from .onvif_rtsp import ChannelCatalog, probe_onvif_profile_s, build_rtsp_url

__all__ = [
    "ChannelState", "DeviceSource", "HeartbeatRegistry",
    "MockStreamProducer", "ChannelCatalog", "probe_onvif_profile_s", "build_rtsp_url",
]
