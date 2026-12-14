"""The base of every enum the SDK exports."""

from __future__ import annotations

from enum import Enum


class _ApiEnum(str, Enum):
    """A `str` enum that prints as its API value on every Python (what 3.11's `StrEnum` does)."""

    def __str__(self) -> str:
        return str(self.value)

    def __format__(self, format_spec: str) -> str:
        return format(str(self.value), format_spec)
