"""Track image downloads still running per user so 'Finish' can wait for them."""
from __future__ import annotations

import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager

_ACTIVE: dict[int, int] = defaultdict(int)


@asynccontextmanager
async def downloading(user_id: int):
    _ACTIVE[user_id] += 1
    try:
        yield
    finally:
        _ACTIVE[user_id] -= 1
        if _ACTIVE[user_id] <= 0:
            _ACTIVE.pop(user_id, None)


async def wait_for_downloads(user_id: int, timeout: float = 120.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while _ACTIVE.get(user_id) and loop.time() < deadline:
        await asyncio.sleep(0.2)
