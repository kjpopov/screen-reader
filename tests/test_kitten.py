import asyncio
import sys
import threading
import wave
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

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

    monkeypatch.setitem(
        sys.modules, "kittencpp", SimpleNamespace(Engine=load, Request=Request)
    )
    return replace(
        settings,
        tts_backend="kitten",
        kitten_model_dir="@mini:/models",
        alignment_enabled=True,
    ), installed


def test_kitten_settings(monkeypatch):
    monkeypatch.setenv("TTS_BACKEND", "Kitten")
    monkeypatch.setenv("KITTEN_MODEL_DIR", "/models/mini")
    settings = Settings.from_env()
    assert settings.tts_backend == "kitten"
    assert settings.kitten_model_dir == "@mini:/models/mini"
    monkeypatch.setenv("TTS_BACKEND", "unknown")
    with pytest.raises(ValueError, match="TTS_BACKEND"):
        create_app(Settings.from_env())


def test_kitten_api(kitten, monkeypatch):
    settings, installed = kitten
    alignment = AsyncMock()
    monkeypatch.setattr("screen_reader.alignment.AlignmentRunner.run", alignment)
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
    alignment.assert_not_awaited()


def test_kitten_validation(kitten):
    settings, installed = kitten
    with TestClient(create_app(settings)) as client:
        for bad in [-1, 1.5, True, "1", len(TEXT.encode()) + 1]:
            with client.websocket_connect("/api/tts/ws") as ws:
                ws.send_json({"text": TEXT, "resumeByte": bad})
                assert ws.receive_json()["type"] == "error"
        assert (
            client.post("/api/tts", data={"text": TEXT, "voice": "juno"}).status_code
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
