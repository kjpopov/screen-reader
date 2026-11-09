import asyncio
import io
import wave

import numpy as np
import pytest

from screen_reader.engine import WoofEngine, float_to_pcm16, pcm16_to_wav
from screen_reader.errors import ModelUnavailable, ValidationError


def test_float_to_pcm16_clips_and_rounds():
    pcm = np.frombuffer(float_to_pcm16(np.array([0.0, 1.0, -1.0, 2.0, -2.0], dtype=np.float32)), dtype="<i2")
    assert pcm.tolist() == [0, 32767, -32767, 32767, -32767]


def test_pcm16_to_wav_roundtrip():
    pcm = b"\x01\x00\x02\x00"
    with wave.open(io.BytesIO(pcm16_to_wav(pcm))) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (24000, 1, 2)
        assert wav.readframes(wav.getnframes()) == pcm


def test_missing_weights_is_model_unavailable(tmp_path):
    engine = WoofEngine(tmp_path)
    with pytest.raises(ModelUnavailable, match="hf download"):
        asyncio.run(engine.synthesize("hello"))
    engine.close()


def test_unknown_voice_rejected(tmp_path):
    engine = WoofEngine(tmp_path)
    with pytest.raises(ValidationError):
        asyncio.run(engine.synthesize("hello", "alba"))
    engine.close()


def test_synthesize_uses_cached_voice_model(tmp_path, monkeypatch):
    engine = WoofEngine(tmp_path)
    loads = []

    class Fake:
        def __call__(self, text):
            return np.array([0.5], dtype=np.float32)

    def fake_load(voice):
        loads.append(voice)
        return Fake()

    monkeypatch.setattr(engine, "_load", fake_load)

    async def scenario():
        return [await engine.synthesize("a", "mira"), await engine.synthesize("b", "mira")]

    first, second = asyncio.run(scenario())
    assert first == second == (np.array([0.5]) * 32767).round().astype("<i2").tobytes()
    engine.close()
