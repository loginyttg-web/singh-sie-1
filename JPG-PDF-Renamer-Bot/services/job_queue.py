"""Bounded FIFO job queue for heavy PDF/merge work.

Up to ``MAX_CONCURRENT_JOBS`` jobs build/upload at the same time (CPU, disk and
Telegram bandwidth are shared). Extra jobs wait in arrival order and their
position is shown to the user.
"""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

from config import MAX_CONCURRENT_JOBS

_slots: asyncio.Semaphore | None = None
_waiting: list[str] = []
_running: set[str] = set()


def _semaphore() -> asyncio.Semaphore:
    global _slots
    if _slots is None:
        _slots = asyncio.Semaphore(MAX_CONCURRENT_JOBS)
    return _slots


def queue_snapshot() -> tuple[int, int, int]:
    """Return (running, waiting, limit)."""
    return len(_running), len(_waiting), MAX_CONCURRENT_JOBS


async def run_queued(key: str, factory: Callable[[], Awaitable[None]]) -> None:
    """Wait for a free slot, then run ``factory()``. Cancelling while waiting is safe."""
    _waiting.append(key)
    try:
        await _semaphore().acquire()
    finally:
        if key in _waiting:
            _waiting.remove(key)
    _running.add(key)
    try:
        await factory()
    finally:
        _running.discard(key)
        _semaphore().release()
