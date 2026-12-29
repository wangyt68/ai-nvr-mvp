"""事件采集：模拟事件源写入 events 表（FR-05）。"""
from .collector import emit_event, query_events, EventSimulator

__all__ = ["emit_event", "query_events", "EventSimulator"]
