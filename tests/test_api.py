import struct
from dataclasses import replace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from pocket_reader.app import create_app


def make_pcm_wav(
    pcm: bytes,
    *,
    sample_rate: int = 24000,
    channels: int = 1,
    bits_per_sample: int = 16,
) -> bytes:
    bytes_per_sample = (
        bits_per_sample + 7
    ) // 8

    block_align = (
        channels * bytes_per_sample
    )

    byte_rate = (
        sample_rate * block_align
    )

    fmt_payload = struct.pack(
        "<HHIIHH",
        1,
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
    )

    fmt_chunk = (
        b"fmt "
        + struct.pack(
            "<I",
            len(fmt_payload),
        )
        + fmt_payload
    )

    data_chunk = (
        b"data"
        + struct.pack(
            "<I",
            len(pcm),
        )
        + pcm
    )

    wave_body = (
        b"WAVE"
        + fmt_chunk
        + data_chunk
    )

    return (
        b"RIFF"
        + struct.pack(
            "<I",
            len(wave_body),
        )
        + wave_body
    )


def test_voices(settings):
    app = create_app(settings)

    with TestClient(app) as client:
        response = client.get(
            "/api/voices"
        )

    assert response.status_code == 200
    assert "alba" in response.json()["voices"]


def test_websocket_rejects_empty_text(
    settings,
):
    app = create_app(settings)

    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/tts/ws"
        ) as ws:
            ws.send_json(
                {"text": " "}
            )

            message = ws.receive_json()

    assert message == {
        "type": "error",
        "message": "No text provided.",
    }


def test_websocket_rejects_invalid_base64(
    settings,
):
    app = create_app(settings)

    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/tts/ws"
        ) as ws:
            ws.send_json(
                {
                    "text": "hello",
                    "voice_wav_base64": "%%%",
                }
            )

            message = ws.receive_json()

    assert message["type"] == "error"
    assert "base64" in message["message"]


def test_disabled_alignment_returns_fallback_message(
    settings,
    monkeypatch,
):
    pcm = b"\x00\x00\x01\x00"

    wav = make_pcm_wav(
        pcm,
        bits_per_sample=16,
    )

    synthesize = AsyncMock(
        return_value=wav,
    )

    monkeypatch.setattr(
        "pocket_reader.api."
        "PocketTTSClient.synthesize",
        synthesize,
    )

    alignment = AsyncMock(
        return_value=[],
    )

    monkeypatch.setattr(
        "pocket_reader.api.run_alignment",
        alignment,
    )

    app = create_app(settings)

    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/tts/ws"
        ) as ws:
            ws.send_json(
                {"text": "Hello."}
            )

            format_message = ws.receive_json()
            sentence_message = ws.receive_json()
            pcm_message = ws.receive_bytes()
            audio_done = ws.receive_json()
            alignment_error = ws.receive_json()
            done = ws.receive_json()

    assert format_message == {
        "type": "format",
        "sampleRate": 24000,
        "channels": 1,
        "bitsPerSample": 16,
    }

    assert sentence_message["type"] == "sentence"
    assert pcm_message == pcm

    assert audio_done == {
        "type": "audio_done",
    }

    assert alignment_error == {
        "type": "alignment_error",
        "message": "Forced alignment is disabled.",
    }

    assert done == {
        "type": "done",
    }

    alignment.assert_not_awaited()


def test_non_16_bit_audio_skips_alignment(
    settings,
    monkeypatch,
):
    enabled_settings = replace(
        settings,
        alignment_enabled=True,
    )

    # Two complete 24-bit mono PCM samples.
    pcm = (
        b"\x00\x00\x00"
        b"\x01\x00\x00"
    )

    wav = make_pcm_wav(
        pcm,
        bits_per_sample=24,
    )

    synthesize = AsyncMock(
        return_value=wav,
    )

    monkeypatch.setattr(
        "pocket_reader.api."
        "PocketTTSClient.synthesize",
        synthesize,
    )

    alignment = AsyncMock(
        return_value=[],
    )

    monkeypatch.setattr(
        "pocket_reader.api.run_alignment",
        alignment,
    )

    app = create_app(enabled_settings)

    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/tts/ws"
        ) as ws:
            ws.send_json(
                {"text": "Hello."}
            )

            format_message = ws.receive_json()
            sentence_message = ws.receive_json()
            pcm_message = ws.receive_bytes()
            audio_done = ws.receive_json()
            alignment_error = ws.receive_json()
            done = ws.receive_json()

    assert format_message == {
        "type": "format",
        "sampleRate": 24000,
        "channels": 1,
        "bitsPerSample": 24,
    }

    assert sentence_message["type"] == "sentence"
    assert sentence_message["wordCount"] == 1

    assert pcm_message == pcm

    assert audio_done == {
        "type": "audio_done",
    }

    assert alignment_error["type"] == (
        "alignment_error"
    )

    assert (
        "16-bit PCM"
        in alignment_error["message"]
    )

    assert (
        "24-bit PCM"
        in alignment_error["message"]
    )

    assert done == {
        "type": "done",
    }

    alignment.assert_not_awaited()


def test_16_bit_audio_runs_alignment(
    settings,
    monkeypatch,
):
    enabled_settings = replace(
        settings,
        alignment_enabled=True,
    )

    pcm = b"\x00\x00\x01\x00"

    wav = make_pcm_wav(
        pcm,
        bits_per_sample=16,
    )

    synthesize = AsyncMock(
        return_value=wav,
    )

    monkeypatch.setattr(
        "pocket_reader.api."
        "PocketTTSClient.synthesize",
        synthesize,
    )

    expected_words = [
        {
            "word": "Hello.",
            "wordIndex": 0,
            "start": 0.0,
            "end": 0.2,
        }
    ]

    alignment = AsyncMock(
        return_value=expected_words,
    )

    monkeypatch.setattr(
        "pocket_reader.api.run_alignment",
        alignment,
    )

    app = create_app(enabled_settings)

    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/tts/ws"
        ) as ws:
            ws.send_json(
                {"text": "Hello."}
            )

            format_message = ws.receive_json()
            sentence_message = ws.receive_json()
            pcm_message = ws.receive_bytes()
            audio_done = ws.receive_json()
            alignment_message = ws.receive_json()
            done = ws.receive_json()

    assert format_message == {
        "type": "format",
        "sampleRate": 24000,
        "channels": 1,
        "bitsPerSample": 16,
    }

    assert sentence_message["type"] == "sentence"
    assert pcm_message == pcm

    assert audio_done == {
        "type": "audio_done",
    }

    assert alignment_message == {
        "type": "alignment",
        "words": expected_words,
    }

    assert done == {
        "type": "done",
    }

    alignment.assert_awaited_once_with(
        pcm,
        24000,
        1,
        "Hello.",
        enabled_settings.alignment_timeout_seconds,
    )