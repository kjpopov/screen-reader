import asyncio
import threading
import wave
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace

import kittencpp
import numpy as np
import pytest
from fastapi.testclient import TestClient

from screen_reader.app import create_app
from screen_reader.config import Settings

TEXT = "  🍏 Café. Pay **$12.50** now.\n"


class Request:
    def __init__(self):
        self.stopped = threading.Event()

    def cancel(self):
        self.stopped.set()


class Model:
    sample_rate = 24000
    voices = ("danny", "eleanor")

    def __init__(self, model_dir):
        self.model_dir = model_dir
        self.calls = []
        self.closed = False

    def stream(self, text, voice, receive, *, request, resume_byte):
        self.calls.append((text, voice, resume_byte))
        if text == "fail":
            raise RuntimeError("/private/model")
        offset = 0
        for start, end in [(7, 12), (14, 17), (20, 26), (29, 32)]:
            if resume_byte >= end:
                continue
            word = SimpleNamespace(
                begin_byte=start, end_byte=end, begin_sample=1, end_sample=3
            )
            receive(
                SimpleNamespace(
                    words=[word],
                    sample_offset=offset,
                    samples=np.array([0, 1, -1], dtype=np.float32),
                )
            )
            offset += 3

    def close(self):
        self.closed = True


@pytest.fixture
def kitten(settings, monkeypatch):
    installed = []

    def load(directory):
        model = Model(directory)
        installed.append(model)
        return model

    monkeypatch.setattr(kittencpp, "Engine", load)
    monkeypatch.setattr(kittencpp, "Request", Request)
    return replace(settings, kitten_model_dir="@mini:/models"), installed


def test_kitten_settings(monkeypatch):
    monkeypatch.delenv("KITTEN_MODEL_DIR", raising=False)
    assert Settings.from_env().kitten_model_dir == "@mini"
    monkeypatch.setenv("KITTEN_MODEL_DIR", "/models/mini")
    assert Settings.from_env().kitten_model_dir == "@mini:/models/mini"


def test_kitten_api(kitten):
    settings, installed = kitten
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/voices").json() == {
            "backend": "kitten",
            "voices": ["danny", "eleanor"],
            "default": "eleanor",
        }
        with client.websocket_connect("/api/tts/ws") as ws:
            ws.send_json({"text": TEXT, "resumeByte": 24})
            assert ws.receive_json() == {
                "type": "format",
                "sampleRate": 24000,
                "channels": 1,
                "bitsPerSample": 16,
                "backend": "kitten",
            }
            for offset, start, end in [(0, 20, 26), (3, 29, 32)]:
                assert ws.receive_json() == {
                    "type": "chunk",
                    "sampleOffset": offset,
                    "words": [
                        {
                            "beginByte": start,
                            "endByte": end,
                            "beginSample": 1,
                            "endSample": 3,
                        }
                    ],
                }
                assert ws.receive_bytes() == b"\0\0\xff\x7f\x01\x80"
            assert ws.receive_json() == {"type": "audio_done"}
            assert ws.receive_json() == {"type": "done"}
        result = client.post("/api/tts", data={"text": TEXT, "voice": "Danny"})
        with wave.open(BytesIO(result.content)) as audio:
            assert (audio.getnframes(), audio.getframerate()) == (12, 24000)
        assert len(installed) == 1
        assert installed[0].calls == [(TEXT, "eleanor", 24), (TEXT, "danny", 0)]
        assert installed[0].model_dir == "@mini:/models"
    assert installed[0].closed


def test_kitten_validation(kitten):
    settings, installed = kitten
    with TestClient(create_app(settings)) as client:
        for bad in [-1, 1.5, True, "1", len(TEXT.encode()) + 1]:
            with client.websocket_connect("/api/tts/ws") as ws:
                ws.send_json({"text": TEXT, "resumeByte": bad})
                assert ws.receive_json()["type"] == "error"
        assert (
            client.post("/api/tts", data={"text": TEXT, "voice": "unknown"}).status_code
            == 400
        )
        assert client.post("/api/tts", data={"text": "a\x00b"}).status_code == 400
        assert not installed[0].calls
        result = client.post("/api/tts", data={"text": "fail"})
        assert result.status_code == 502 and "/private" not in result.text


def test_disconnect_releases_worker_and_cancels_only_that_stream(kitten, monkeypatch):
    from screen_reader.api import ClientDisconnected, run_unless_disconnected

    settings, installed = kitten
    engine = create_app(settings).state.engine
    engine.open()
    requests = []
    original = installed[0].stream

    def capture(*args, **kwargs):
        requests.append(kwargs["request"])
        original(*args, **kwargs)

    monkeypatch.setattr(installed[0], "stream", capture)

    async def scenario():
        gone = asyncio.Event()
        delivered = []

        async def blocked(chunk, _pcm):
            delivered.append(chunk.sample_offset)
            gone.set()
            await asyncio.Future()  # A blocked socket send must be cancellable.

        with pytest.raises(ClientDisconnected):
            await run_unless_disconnected(
                engine.stream(TEXT, "danny", 0, blocked), gone.wait
            )
        assert requests[0].stopped.is_set() and delivered == [0]

        async def collect(chunk, _pcm):
            delivered.append(chunk.words[0].begin_byte)

        await engine.stream(TEXT, "eleanor", 24, collect)
        assert delivered == [0, 20, 29] and not requests[1].stopped.is_set()

    try:
        asyncio.run(asyncio.wait_for(scenario(), timeout=5))
    finally:
        engine.close()


def test_kitten_empty_suffix_and_queue_timeout(kitten):
    settings, installed = kitten
    with (
        TestClient(create_app(settings)) as client,
        client.websocket_connect("/api/tts/ws") as ws,
    ):
        ws.send_json({"text": TEXT, "resumeByte": len(TEXT.encode())})
        assert ws.receive_json()["type"] == "format"
        assert ws.receive_json()["type"] == "error"
    with TestClient(create_app(replace(settings, queue_timeout_seconds=-1))) as client:
        assert client.post("/api/tts", data={"text": TEXT}).status_code == 429
        assert not installed[-1].calls


def test_queue_timeout_expires_while_worker_is_blocked(kitten):
    from screen_reader.errors import Overloaded

    settings, installed = kitten
    engine = create_app(replace(settings, max_concurrent_requests=2)).state.engine
    engine.open()

    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()

        async def hold_worker(_chunk, _pcm):
            started.set()
            await release.wait()

        async def read(voice):
            with engine.admit():
                await engine.stream(TEXT, voice, 0, hold_worker)

        running = asyncio.create_task(read("danny"))
        try:
            await started.wait()
            engine.queue_timeout = 0.05
            with pytest.raises(Overloaded):
                await asyncio.wait_for(read("eleanor"), timeout=1)
            with engine.admit():  # The timed-out request released its slot.
                assert not running.done()
        finally:
            release.set()
            await running
        engine.queue_timeout = settings.queue_timeout_seconds
        await read("danny")

    try:
        asyncio.run(asyncio.wait_for(scenario(), timeout=5))
    finally:
        engine.close()
    assert installed[0].calls == [(TEXT, "danny", 0)] * 2


def test_default_app_serves_reader_and_voices(kitten, monkeypatch):
    monkeypatch.delenv("KITTEN_MODEL_DIR", raising=False)
    _, installed = kitten
    with TestClient(create_app()) as client:
        assert client.get("/api/voices").json()["default"] == "eleanor"
        assert installed[0].model_dir == "@mini"
        page = client.get("/")
        assert page.status_code == 200 and "kittencpp" in page.text
        assert client.get("/static/app.js").status_code == 200
        assert (
            "javascript" in client.get("/static/timeline.mjs").headers["content-type"]
        )


@pytest.mark.parametrize(
    "data", [{"text": " "}, {"text": "x" * 1001}, {"text": TEXT, "voice": "unknown"}]
)
def test_rejects_invalid_requests_before_synthesis(kitten, data):
    settings, installed = kitten
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/tts", data=data).status_code == 400
        with client.websocket_connect("/api/tts/ws") as ws:
            ws.send_json(data)
            assert ws.receive_json()["type"] == "error"
        assert not installed[0].calls


def test_overloaded_requests_do_not_reach_model(kitten):
    settings, installed = kitten
    app = create_app(replace(settings, max_concurrent_requests=1))
    with TestClient(app) as client:
        with app.state.engine.admit():
            assert client.post("/api/tts", data={"text": TEXT}).status_code == 429
            with client.websocket_connect("/api/tts/ws") as ws:
                ws.send_json({"text": TEXT})
                assert "busy" in ws.receive_json()["message"]
        assert not installed[0].calls
        assert client.post("/api/tts", data={"text": TEXT}).status_code == 200


def test_websocket_errors_are_safe(kitten):
    settings, _ = kitten
    with TestClient(create_app(settings)) as client:
        for data in [[], {"text": "fail"}]:
            with client.websocket_connect("/api/tts/ws") as ws:
                ws.send_json(data)
                if data:
                    assert ws.receive_json()["type"] == "format"
                message = ws.receive_json()
                assert (
                    message["type"] == "error" and "/private" not in message["message"]
                )


def test_invalid_pack_is_closed_on_startup_failure(kitten, monkeypatch):
    from screen_reader.errors import ModelUnavailable

    settings, installed = kitten
    monkeypatch.setattr(Model, "voices", ())
    with pytest.raises(ModelUnavailable), TestClient(create_app(settings)):
        pytest.fail("Started with an empty voice pack")
    assert installed[0].closed


def test_disconnect_cancels_queued_synthesis(kitten):
    from fastapi import Request as HttpRequest

    from screen_reader.api import (
        ClientDisconnected,
        run_unless_disconnected,
        wait_for_http_disconnect,
    )

    settings, installed = kitten
    engine = create_app(settings).state.engine
    engine.open()

    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()

        async def hold_worker(_chunk, _pcm):
            started.set()
            await release.wait()

        async def receive():
            return {"type": "http.disconnect"}

        running = asyncio.create_task(engine.stream(TEXT, "danny", 0, hold_worker))
        try:
            await started.wait()
            request = HttpRequest({"type": "http"}, receive)
            with pytest.raises(ClientDisconnected):
                await run_unless_disconnected(
                    engine.stream(TEXT, "eleanor", 0, hold_worker),
                    lambda: wait_for_http_disconnect(request),
                )
        finally:
            release.set()
            await running

    try:
        asyncio.run(asyncio.wait_for(scenario(), timeout=5))
    finally:
        engine.close()
    assert installed[0].calls == [(TEXT, "danny", 0)]


def test_disconnect_wins_when_synthesis_finishes_at_the_same_time():
    import asyncio

    from screen_reader.api import ClientDisconnected, run_unless_disconnected

    async def scenario():
        work = asyncio.get_running_loop().create_future()
        work.set_result(b"pcm")
        disconnected = asyncio.Event()
        disconnected.set()
        with pytest.raises(ClientDisconnected):
            await run_unless_disconnected(work, disconnected.wait)

    asyncio.run(scenario())
