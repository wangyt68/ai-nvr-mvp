"""规则解析词典与槽位抽取辅助（通道号/分组/时间/名称）。"""
from __future__ import annotations

import re
from datetime import datetime

from shared.utils import parse_time_range

# 通道编号表达：1号通道 / 第2路 / 3号摄像头 / @4 / ch5
CHANNEL_NUM_RE = re.compile(
    r"(?:@|ch|CH)?\s*(\d{1,2})\s*(?:号|路|第)?\s*(?:通道|摄像头|机位|监控|路)?",
    flags=re.I,
)
EXPLICIT_CHANNEL_RE = re.compile(
    r"(?:第\s*(\d{1,3})\s*(?:路|个|号)?|(\d{1,3})\s*号\s*(?:通道|摄像头|机位|监控)?|"
    r"@\s*(\d{1,3})|(?:ch|CH)\s*(\d{1,3}))"
)
# 分组/批量表达：一楼所有 / 东门全部 / 所有通道
# 收紧：必须带「所有/全部/每一」量词，或本身是楼层/区域前缀，避免把「把那个门」误判为分组
GROUP_ALL_RE = re.compile(
    r"((?:(?:[一二三四五六七八九十\d]+\s*(?:楼|层|区|栋|排))|(?:[\u4e00-\u9fff]{1,4}(?:门|区)))"
    r"\s*(?:的)?\s*(?:所有|全部|每一)"
    r"|(?:[一二三四五六七八九十\d]+\s*(?:楼|层|区|栋|排))"
    r"|(?:所有|全部))"
)
TIME_RANGE_EXPLICIT_RE = re.compile(
    r"(\d{1,2}:\d{2})\s*(?:到|至|-|~)\s*(\d{1,2}:\d{2})"
)


def extract_channel_numbers(text: str) -> list[int]:
    """抽取明确通道编号（去重，保持出现顺序）；仅匹配显式形式，避免把时间数字当通道。"""
    out: list[int] = []
    for m in EXPLICIT_CHANNEL_RE.finditer(text):
        val = next((g for g in m.groups() if g is not None), None)
        if val is not None:
            n = int(val)
            if 1 <= n <= 9999 and n not in out:
                out.append(n)
    return out


def extract_group_expr(text: str) -> str | None:
    """抽取批量分组关键字（如「一楼」「东门」「所有」）。"""
    m = GROUP_ALL_RE.search(text)
    if not m:
        return None
    token = m.group(1).strip()
    return token or None


def parse_time_slot(text: str, now: datetime | None = None) -> dict[str, int] | None:
    """复用 shared.utils.parse_time_range 解析时间槽位。"""
    return parse_time_range(text, now=now)


def has_explicit_time_range(text: str) -> bool:
    """是否含明确的 HH:MM 到 HH:MM 起止区间（E-04：仅「昨天」对回放仍属歧义）。"""
    return TIME_RANGE_EXPLICIT_RE.search(text) is not None


def extract_new_name(text: str) -> str | None:
    """抽取「改名为『xxx』」/「重命名为 xxx」中的新名称。"""
    patterns = (
        r"(?:改名|重命名|命名为|名称改为|改为)\s*(?:为|成)?\s*[『\"“']?([^『』\"”'，,。；;]+)[』\"”']?",
        r"(?:重命名|改名)\s*\d{1,2}\s*号\s*(?:通道|摄像头)?\s*(?:为|成|叫)\s*"
        r"[『\"“']?([^『』\"”'，,。；;]+)[』\"”']?",
    )
    for p in patterns:
        m = re.search(p, text)
        if m:
            val = m.group(1).strip().strip("『』\"”' ")
            # 去掉可能被一并捕获的前缀通道号，如「3号为西门」→「西门」
            val = re.sub(r"^\s*\d{1,2}\s*号\s*(?:通道|摄像头|机位)?\s*(?:为|成|叫)?\s*", "", val)
            if val:
                return val[:32]
    return None
