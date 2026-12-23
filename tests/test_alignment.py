import asyncio
import time

import pytest

from screen_reader.alignment import AlignmentRunner
from screen_reader.errors import AlignmentFailed


def sleeper(conn):
    conn.recv()
    conn.send(("ok", []))
    conn.recv()
    time.sleep(60)


def test_timeout_terminates_worker(monkeypatch):
    runner = AlignmentRunner()

    monkeypatch.setattr("screen_reader.alignment_worker.worker_main", sleeper)

    async def scenario():
        for _ in range(2):
            # Wait for the spawned worker before timing out its second job.
            assert await runner.run(b"", 24000, 1, "ready", 10) == []
            with pytest.raises(AlignmentFailed, match="timed out"):
                await runner.run(b"", 24000, 1, "x", 0.3)
            assert runner._process is None

    asyncio.run(scenario())
    runner.close()


def test_busy_runner_rejects():
    runner = AlignmentRunner(max_pending=0)
    with pytest.raises(AlignmentFailed, match="busy"):
        asyncio.run(runner.run(b"", 24000, 1, "x", 1))
