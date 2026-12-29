"""Parallel MTProto uploads for large documents.

Telethon's ``send_file`` uploads one 512 KiB part at a time. For files above
Telegram's 10 MiB "big file" threshold this module sends several
``SaveBigFilePartRequest`` calls concurrently over the same client connection,
then sends the resulting ``InputFileBig`` as a normal document. Any failure
before the send falls back to ``client.send_file`` so uploads stay reliable.
"""
from __future__ import annotations

import asyncio
import logging
import math
import random
from pathlib import Path

from telethon.tl.functions.upload import SaveBigFilePartRequest
from telethon.tl.types import InputFileBig

log = logging.getLogger(__name__)

_PART_SIZE = 512 * 1024
_WORKERS = 4
_BIG_FILE_MIN = 10 * 1024 * 1024  # Telegram requires the "big file" API above 10 MiB.


async def _upload_big(client, path: Path, size: int, progress_callback) -> InputFileBig:
    part_count = math.ceil(size / _PART_SIZE)
    file_id = random.getrandbits(63)
    semaphore = asyncio.Semaphore(_WORKERS)
    uploaded = 0

    with path.open("rb") as handle:
        async def send_part(index: int) -> None:
            nonlocal uploaded
            async with semaphore:
                # seek+read are synchronous (no await between them), so sharing one handle is safe.
                handle.seek(index * _PART_SIZE)
                data = handle.read(_PART_SIZE)
                ok = await client(SaveBigFilePartRequest(file_id, index, part_count, data))
                if not ok:
                    raise IOError(f"Telegram rejected upload part {index}.")
                uploaded += len(data)
                if progress_callback:
                    result = progress_callback(min(size, uploaded), size)
                    if asyncio.iscoroutine(result):
                        await result

        tasks = [asyncio.ensure_future(send_part(i)) for i in range(part_count)]
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    return InputFileBig(file_id, part_count, path.name)


async def send_file_fast(client, entity, path, *, progress_callback=None, **send_kwargs):
    """Upload ``path`` (parallel for big files) and send it to ``entity``.

    Accepts the same keyword arguments as ``client.send_file`` (caption, force_document, ...).
    ``part_size_kb`` is ignored here; the parallel path always uses Telegram's 512 KiB parts.
    """
    path = Path(path)
    size = path.stat().st_size
    send_kwargs.pop("part_size_kb", None)
    if size < _BIG_FILE_MIN:
        return await client.send_file(
            entity, str(path), part_size_kb=512, progress_callback=progress_callback, **send_kwargs,
        )
    try:
        handle = await _upload_big(client, path, size, progress_callback)
    except Exception:
        log.warning("Parallel upload failed; falling back to standard upload.", exc_info=True)
        return await client.send_file(
            entity, str(path), part_size_kb=512, progress_callback=progress_callback, **send_kwargs,
        )
    return await client.send_file(entity, handle, **send_kwargs)
