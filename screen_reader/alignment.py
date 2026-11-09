from __future__ import annotations

import asyncio
import logging
import multiprocessing

from .errors import AlignmentFailed

log = logging.getLogger(__name__)

MSG_FAILED = "Forced alignment failed."
MSG_TIMEOUT = "Forced alignment timed out."
MSG_BUSY = "Forced alignment is busy."


class AlignmentRunner:
    """Runs the memory-heavy aligner in a dedicated child process.

    The child is owned by this object: it is started lazily, reused between
    jobs, and terminated and reaped on timeout, cancellation, and `close()`, so
    an OOM/SIGKILL or a runaway job cannot take down (or pile up behind)
    uvicorn. Jobs are serialized; at most `max_pending` may wait.
    """

    def __init__(self, max_pending: int = 2):
        self.max_pending = max_pending
        self._pending = 0
        self._lock = asyncio.Lock()
        self._process = None
        self._conn = None

    def _ensure_worker(self):
        if self._process is not None and self._process.is_alive():
            return self._conn
        self._kill()
        from .alignment_worker import worker_main

        ctx = multiprocessing.get_context("spawn")
        parent, child = ctx.Pipe()
        process = ctx.Process(target=worker_main, args=(child,), daemon=True)
        process.start()
        child.close()
        self._process, self._conn = process, parent
        return parent

    def _kill(self) -> None:
        process, conn = self._process, self._conn
        self._process = self._conn = None
        if process is not None:
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=2)
            else:
                process.join(timeout=0)
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _roundtrip(conn, job):
        conn.send(job)
        return conn.recv()

    async def run(self, pcm: bytes, sample_rate: int, channels: int, text: str,
                  timeout: float) -> list[dict]:
        if self._pending >= self.max_pending:
            raise AlignmentFailed(MSG_BUSY)
        self._pending += 1
        try:
            async with self._lock:
                loop = asyncio.get_running_loop()
                try:
                    conn = self._ensure_worker()
                    future = loop.run_in_executor(
                        None, self._roundtrip, conn, (pcm, sample_rate, channels, text)
                    )
                    status, payload = await asyncio.wait_for(future, timeout=timeout)
                except asyncio.TimeoutError as exc:
                    log.warning("Forced alignment exceeded %.1fs; terminating worker", timeout)
                    self._kill()
                    raise AlignmentFailed(MSG_TIMEOUT) from exc
                except asyncio.CancelledError:
                    self._kill()
                    raise
                except Exception as exc:
                    log.exception("Forced alignment worker died")
                    self._kill()
                    raise AlignmentFailed(MSG_FAILED) from exc
                if status != "ok":
                    log.error("Forced alignment failed: %s", payload)
                    raise AlignmentFailed(MSG_FAILED)
                return payload
        finally:
            self._pending -= 1

    def close(self) -> None:
        self._kill()
