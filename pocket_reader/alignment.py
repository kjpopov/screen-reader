from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from .alignment_worker import align

log = logging.getLogger(__name__)
_pool: ProcessPoolExecutor | None = None


def _get_pool() -> ProcessPoolExecutor:
    global _pool
    if _pool is None:
        _pool = ProcessPoolExecutor(max_workers=1)
    return _pool


def _discard_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.shutdown(wait=False, cancel_futures=True)
    _pool = None


async def run_alignment(pcm: bytes, sample_rate: int, channels: int, text: str,
                        timeout: float) -> list[dict]:
    """Run the memory-heavy model outside uvicorn so OOM kills only a worker."""
    loop = asyncio.get_running_loop()
    try:
        future = loop.run_in_executor(_get_pool(), align, pcm, sample_rate, channels, text)
        return await asyncio.wait_for(future, timeout=timeout)
    except (BrokenProcessPool, asyncio.TimeoutError):
        _discard_pool()
        raise
