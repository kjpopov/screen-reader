import asyncio
import io
import wave

import numpy as np
import pytest

from screen_reader.engine import WoofEngine, float_to_pcm16, pcm16_to_wav
from screen_reader.errors import ModelUnavailable, Overloaded, ValidationError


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
    with pytest.raises(ModelUnavailable, match="Speech model unavailable"):
        asyncio.run(engine.synthesize("hello"))
    engine.close()


def test_unknown_voice_rejected(tmp_path):
    engine = WoofEngine(tmp_path)
    with pytest.raises(ValidationError):
        asyncio.run(engine.synthesize("hello", "alba"))
    engine.close()


def _install_fake_woof(tmp_path, monkeypatch, constructed):
    import sys
    import types

    (tmp_path / "woof_int8.npz").write_bytes(b"x")

    class Woof:
        norm = None

        def __init__(self, weights, voice):
            constructed.append(voice)

        def __call__(self, text):
            return np.array([0.5], dtype=np.float32)

    module = types.ModuleType("underdog_woof")
    module.Woof = Woof
    monkeypatch.setitem(sys.modules, "underdog_woof", module)
    monkeypatch.delitem(sys.modules, "underdog_woof.textsplit", raising=False)


def test_synthesize_uses_cached_voice_model(tmp_path, monkeypatch):
    constructed = []
    _install_fake_woof(tmp_path, monkeypatch, constructed)
    engine = WoofEngine(tmp_path)

    async def scenario():
        return await asyncio.gather(
            engine.synthesize("a", "mira"),
            engine.synthesize("b", "mira"),
            engine.synthesize("c", "juno"),
            engine.synthesize("d", "juno"),
        )

    results = asyncio.run(scenario())
    assert results[0] == results[1] == (np.array([0.5]) * 32767).round().astype("<i2").tobytes()
    assert sorted(constructed) == ["juno", "mira"]
    engine.close()


def test_admit_rejects_when_full(tmp_path):
    engine = WoofEngine(tmp_path, max_requests=1)
    with engine.admit():
        with pytest.raises(Overloaded):
            with engine.admit():
                pass
    with engine.admit():
        pass


def test_long_unpunctuated_input_is_rewrapped(tmp_path, monkeypatch):
    class Model:
        norm = None

        def __init__(self):
            self.calls = []

        def __call__(self, text):
            self.calls.append(text)
            return np.zeros(10, dtype=np.float32)

    inputs = WoofEngine._model_inputs(Model(), "hello " * 250)
    assert len(inputs) > 1
    assert all(len(chunk) <= 200 for chunk in inputs)
    assert WoofEngine._model_inputs(Model(), "Short text.") == ["Short text."]
