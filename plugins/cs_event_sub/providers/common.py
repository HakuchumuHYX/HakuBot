"""跨数据源公共组件：轻量 TTL 缓存与日期在赛判断。"""

from __future__ import annotations

import time
from collections import OrderedDict
from datetime import date, datetime
from typing import Generic, TypeVar

T = TypeVar("T")


class TTLCache(Generic[T]):
    """基于 monotonic 时刻的内存 LRU 缓存；按调用方给定的 max_age 判断新鲜度。"""

    def __init__(self, max_size: int = 256) -> None:
        self._max_size = max_size
        self._items: OrderedDict[str, tuple[float, T]] = OrderedDict()

    def get(self, key: str, max_age: float) -> T | None:
        cached = self._items.get(key)
        if cached is not None and time.monotonic() - cached[0] < max_age:
            self._items.move_to_end(key)
            return cached[1]
        return None

    def set(self, key: str, value: T) -> None:
        self._items[key] = (time.monotonic(), value)
        self._items.move_to_end(key)
        while len(self._items) > self._max_size:
            self._items.popitem(last=False)

    def clear(self) -> None:
        self._items.clear()


def is_date_ongoing(start_date: str, end_date: str, tz) -> bool:
    """按完整起止日期（YYYY-MM-DD）判断赛事当前是否进行中。"""
    today = datetime.now(tz).date()
    return date.fromisoformat(start_date) <= today <= date.fromisoformat(end_date)
