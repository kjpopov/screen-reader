import asyncio
import time

import pytest

from screen_reader import alignment
from screen_reader.alignment import AlignmentRunner
from screen_reader.errors import AlignmentFailed


def sleeper(conn):
    while True:
        conn.recv()
        time.sleep(60)


def test_timeout_terminates_worker(monkeypatch):
    runner = AlignmentRunner()

    def ensure():
        import multiprocessing

        if runner._process is None or not runner._process.is_alive():
            ctx = multiprocessing.get_context("fork")
            parent, child = ctx.Pipe()
            runner._process = ctx.Process(target=sleeper, args=(child,), daemon=True)
            runner._process.start()
            runner._conn = parent
        return runner._conn

    monkeypatch.setattr(runner, "_ensure_worker", ensure)

    async def scenario():
        pids = []
        for _ in range(2):
            with pytest.raises(AlignmentFailed, match="timed out"):
                await runner.run(b"", 24000, 1, "x", 0.3)
            assert runner._process is None
            pids.append(None)
        return pids

    asyncio.run(scenario())
    runner.close()


def test_busy_runner_rejects(monkeypatch):
    runner = AlignmentRunner(max_pending=0)
    with pytest.raises(AlignmentFailed, match="busy"):
        asyncio.run(runner.run(b"", 24000, 1, "x", 1))
