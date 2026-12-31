"""Pluggable resource adapters: read_state / apply / restore."""
from .base import BaseAdapter
from .mock import MockAdapter
from .rest import RestAdapter

__all__ = ["BaseAdapter", "MockAdapter", "RestAdapter"]
