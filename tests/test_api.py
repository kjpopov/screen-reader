import wave
from dataclasses import replace
from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from screen_reader.app import create_app
from screen_reader.config import Settings
from screen_reader.errors import ModelUnavailable

PCM = b"\x00\x00\x01\x00"


def make_app(settings, monkeypatch, *, pcm=PCM, error=None):
    synthesize = AsyncMock(return_value=pcm, side_effect=error)
    monkeypatch.setattr("screen_reader.engine.WoofEngine.synthesize", synthesize)
    return create_app(settings), synthesize


def test_voices(settings):
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/voices")

    assert response.status_code == 200
    assert response.json() == {"voices": ["juno", "mira"], "default": "juno"}


def test_websocket_rejects_empty_text(settings):
    with TestClient(create_app(settings)) as client:
        with client.websocket_connect("/api/tts/ws") as ws:
            ws.send_json({"text": " "})
            message = ws.receive_json()

    assert message == {"type": "error", "message": "No text provided."}


def test_websocket_rejects_unknown_voice(settings, monkeypatch):
    app, synthesize = make_app(settings, monkeypatch)

    with TestClient(app) as client:
        with client.websocket_connect("/api/tts/ws") as ws:
            ws.send_json({"text": "hello", "voice": "alba"})
            message = ws.receive_json()

    assert message["type"] == "error"
    assert "Unknown voice" in message["message"]
    synthesize.assert_not_awaited()


def test_websocket_streams_sentences(settings, monkeypatch):
    app, synthesize = make_app(settings, monkeypatch)

    with TestClient(app) as client:
        with client.websocket_connect("/api/tts/ws") as ws:
            ws.send_json({"text": "Hello there. Second one.", "voice": "mira"})

            messages = [ws.receive_json()]
            for _ in range(2):
                messages.append(ws.receive_json())
                assert ws.receive_bytes() == PCM
            messages += [ws.receive_json(), ws.receive_json(), ws.receive_json()]

    assert messages[0] == {
        "type": "format",
        "sampleRate": 24000,
        "channels": 1,
        "bitsPerSample": 16,
    }
    assert messages[1] == {
        "type": "sentence",
        "index": 0,
        "text": "Hello there.",
        "wordStart": 0,
        "wordCount": 2,
        "wordStarts": [0, 1 / 24000],
        "duration": 2 / 24000,
    }
    assert messages[2]["wordStart"] == 2
    assert messages[3] == {"type": "audio_done"}
    assert messages[4] == {
        "type": "alignment_error",
        "message": "Forced alignment is disabled.",
    }
    assert messages[5] == {"type": "done"}
    assert [call.args for call in synthesize.await_args_list] == [
        ("Hello there.", "mira"),
        ("Second one.", "mira"),
    ]


def test_websocket_defaults_to_juno(settings, monkeypatch):
    app, synthesize = make_app(settings, monkeypatch)

    with TestClient(app) as client:
        with client.websocket_connect("/api/tts/ws") as ws:
            ws.send_json({"text": "Hello."})
            while ws.receive()["type"] != "websocket.close" and synthesize.await_count == 0:
                pass

    assert synthesize.await_args.args == ("Hello.", "juno")


def test_websocket_reports_model_unavailable(settings, monkeypatch):
    app, _ = make_app(settings, monkeypatch, error=ModelUnavailable("weights missing"))

    with TestClient(app) as client:
        with client.websocket_connect("/api/tts/ws") as ws:
            ws.send_json({"text": "Hello."})
            format_message = ws.receive_json()
            error = ws.receive_json()

    assert format_message["type"] == "format"
    assert error == {"type": "error", "message": "weights missing"}


def test_enabled_alignment_runs_on_full_audio(settings, monkeypatch):
    enabled = replace(settings, alignment_enabled=True)
    app, _ = make_app(enabled, monkeypatch)
    words = [{"word": "Hello.", "wordIndex": 0, "start": 0.0, "end": 0.2}]
    alignment = AsyncMock(return_value=words)
    monkeypatch.setattr("screen_reader.alignment.AlignmentRunner.run", alignment)

    with TestClient(app) as client:
        with client.websocket_connect("/api/tts/ws") as ws:
            ws.send_json({"text": "Hello."})
            ws.receive_json()
            ws.receive_json()
            ws.receive_bytes()
            assert ws.receive_json() == {"type": "audio_done"}
            assert ws.receive_json() == {"type": "alignment", "words": words}
            assert ws.receive_json() == {"type": "done"}

    alignment.assert_awaited_once_with(PCM, 24000, 1, "Hello.", enabled.alignment_timeout_seconds)


def test_alignment_failure_is_reported(settings, monkeypatch):
    enabled = replace(settings, alignment_enabled=True)
    app, _ = make_app(enabled, monkeypatch)
    monkeypatch.setattr("screen_reader.alignment.AlignmentRunner.run", AsyncMock(side_effect=RuntimeError("boom")))

    with TestClient(app) as client:
        with client.websocket_connect("/api/tts/ws") as ws:
            ws.send_json({"text": "Hello."})
            for _ in range(2):
                ws.receive_json()
            ws.receive_bytes()
            ws.receive_json()
            assert ws.receive_json() == {"type": "alignment_error", "message": "Forced alignment failed."}
            assert ws.receive_json() == {"type": "done"}


def test_http_tts_returns_wav(settings, monkeypatch):
    app, synthesize = make_app(settings, monkeypatch)

    with TestClient(app) as client:
        response = client.post("/api/tts", data={"text": "One. Two.", "voice": "juno"})

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    with wave.open(BytesIO(response.content)) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (24000, 1, 2)
        assert wav.readframes(wav.getnframes()) == PCM * 2
    assert synthesize.await_count == 2


def test_http_tts_validation_and_unavailable_status(settings, monkeypatch):
    app, _ = make_app(settings, monkeypatch, error=ModelUnavailable("weights missing"))

    with TestClient(app) as client:
        assert client.post("/api/tts", data={"text": " "}).status_code == 400
        assert client.post("/api/tts", data={"text": "hi", "voice": "x"}).status_code == 400
        response = client.post("/api/tts", data={"text": "hi"})

    assert response.status_code == 503
    assert response.json() == {"error": "weights missing"}


def test_overloaded_http_returns_429(settings, monkeypatch):
    app, _ = make_app(settings, monkeypatch)
    app.state.engine.max_requests = 0

    with TestClient(app) as client:
        response = client.post("/api/tts", data={"text": "hi"})

    assert response.status_code == 429


def test_overloaded_websocket_reports_error(settings, monkeypatch):
    app, _ = make_app(settings, monkeypatch)
    app.state.engine.max_requests = 0

    with TestClient(app) as client:
        with client.websocket_connect("/api/tts/ws") as ws:
            ws.send_json({"text": "hi"})
            message = ws.receive_json()

    assert message["type"] == "error"


def test_long_unpunctuated_text_is_split(settings, monkeypatch):
    big = replace(settings, max_text_chars=5000)
    app, synthesize = make_app(big, monkeypatch)

    with TestClient(app) as client:
        response = client.post("/api/tts", data={"text": "hello " * 250})

    assert response.status_code == 200
    assert synthesize.await_count > 1
    assert all(len(call.args[0]) <= 300 for call in synthesize.await_args_list)


def test_internal_errors_are_not_leaked(settings, monkeypatch, tmp_path):
    # Real engine, no weights on disk: the public message must not reveal paths.
    with TestClient(create_app(settings)) as client:
        response = client.post("/api/tts", data={"text": "hi"})
        with client.websocket_connect("/api/tts/ws") as ws:
            ws.send_json({"text": "hi"})
            ws.receive_json()
            message = ws.receive_json()

    assert response.status_code == 503
    for text in (response.text, str(message)):
        assert str(tmp_path) not in text
        assert "hf download" not in text


def test_disconnect_wins_when_synthesis_finishes_at_the_same_time():
    import asyncio

    from screen_reader.api import ClientDisconnected, run_unless_disconnected

    async def scenario():
        work = asyncio.get_running_loop().create_future()
        work.set_result(PCM)
        disconnected = asyncio.Event()
        disconnected.set()
        with pytest.raises(ClientDisconnected):
            await run_unless_disconnected(work, disconnected.wait)

    asyncio.run(scenario())


def test_disconnect_cancels_queued_synthesis(settings, monkeypatch):
    import asyncio
    import threading

    from fastapi import Request

    from screen_reader.api import ClientDisconnected, run_unless_disconnected, wait_for_http_disconnect
    from screen_reader.engine import WoofEngine

    started = threading.Event()
    release = threading.Event()
    calls = []

    def slow(self, text, voice, deadline):
        calls.append(text)
        started.set()
        release.wait(5)
        return PCM

    monkeypatch.setattr(WoofEngine, "_synthesize", slow)
    engine = WoofEngine(settings.woof_model_dir)

    async def scenario():
        running = asyncio.ensure_future(engine.synthesize("first", "juno"))
        await asyncio.get_running_loop().run_in_executor(None, started.wait, 5)

        gone = asyncio.Event()

        async def receive():
            await gone.wait()
            return {"type": "http.disconnect"}

        request = Request({"type": "http"}, receive)
        queued = asyncio.ensure_future(
            run_unless_disconnected(engine.synthesize("second", "juno"), lambda: wait_for_http_disconnect(request))
        )
        await asyncio.sleep(0.05)
        gone.set()
        with pytest.raises(ClientDisconnected):
            await queued
        release.set()
        await running

    asyncio.run(scenario())
    engine.close()
    assert calls == ["first"]


def test_index_is_served_from_package(settings):
    with TestClient(create_app(Settings.from_env())) as client:
        assert client.get("/").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert "javascript" in client.get("/static/timeline.mjs").headers["content-type"]
