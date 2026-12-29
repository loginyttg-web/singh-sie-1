"""Higher-throughput MTProto media downloads for large Telegram files.

Telethon's default downloader fetches one 512 KiB part at a time. For large
files this helper pipelines four independent strided iterators and writes each
part to its correct offset, while preserving the same progress callback shape.
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
from pathlib import Path
from typing import Callable

_CHUNK_SIZE = 512 * 1024  # Telegram's maximum media part size.
_WORKERS = 6
# Files at/above this size use the parallel path; smaller ones use Telethon's simple download.
FAST_MIN_BYTES = 1 * 1024 * 1024

log = logging.getLogger(__name__)


async def download_media_fast(client, message, destination: str | Path, file_size: int,
                              progress_callback: Callable[[int, int], object] | None = None) -> str:
    """Download a message's media with pipelined MTProto requests to a file."""
    if file_size <= 0:
        raise ValueError("A known positive file size is required for a parallel download.")
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    workers = min(_WORKERS, max(1, math.ceil(file_size / _CHUNK_SIZE)))
    stride = _CHUNK_SIZE * workers
    total_parts = math.ceil(file_size / _CHUNK_SIZE)
    completed = 0
    progress_lock = asyncio.Lock()

    with path.open("w+b") as output:
        output.truncate(file_size)

        async def fetch_lane(lane: int) -> None:
            nonlocal completed
            offset = lane * _CHUNK_SIZE
            if offset >= file_size:
                return
            async for chunk in client.iter_download(
                message.media,
                offset=offset,
                stride=stride,
                limit=math.ceil((file_size - offset) / stride),
                chunk_size=_CHUNK_SIZE,
                request_size=_CHUNK_SIZE,
                file_size=file_size,
            ):
                position = offset
                # Each iterator advances by stride between yielded chunks.
                # Its next start is tracked locally rather than using shared state.
                if not chunk:
                    break
                output.seek(position)
                output.write(chunk)
                offset += stride
                async with progress_lock:
                    completed += 1
                    if progress_callback:
                        result = progress_callback(min(file_size, completed * _CHUNK_SIZE), file_size)
                        if asyncio.iscoroutine(result):
                            await result

        await asyncio.gather(*(fetch_lane(lane) for lane in range(workers)))
        output.flush()
        os.fsync(output.fileno())

    if path.stat().st_size != file_size:
        raise IOError(f"Parallel download size mismatch: expected {file_size}, got {path.stat().st_size}.")
    if completed != total_parts:
        raise IOError(f"Parallel download was incomplete: expected {total_parts} parts, got {completed}.")
    return str(path)


async def download_message_media(client, message, destination: str | Path, file_size: int | None,
                                 progress_callback: Callable[[int, int], object] | None = None) -> str:
    """Download media with the parallel path when worthwhile, falling back to Telethon.

    Returns the path of the downloaded file. Any parallel failure falls back to
    ``client.download_media`` so a transient MTProto error never loses the file.
    """
    path = Path(destination)
    if file_size and file_size >= FAST_MIN_BYTES:
        try:
            return await download_media_fast(client, message, path, int(file_size), progress_callback)
        except Exception:
            log.warning("Parallel download failed; falling back to standard download.", exc_info=True)
            path.unlink(missing_ok=True)
    result = await client.download_media(message, file=str(path))
    return str(result) if result else ""
