"""消歧：通道别名/时间槽位歧义时主动反问，禁止猜测（FR-12 / M7 / E-02 / E-04）。"""
from .engine import (
    ChannelEntry, Resolution, Disambiguator, match_channels,
    authorized_ids, catalog_from_list,
)

__all__ = [
    "ChannelEntry", "Resolution", "Disambiguator", "match_channels",
    "authorized_ids", "catalog_from_list",
]
