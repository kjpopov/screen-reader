from __future__ import annotations

import asyncio
import io
import logging
import sys
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from .errors import ModelUnavailable, SynthesisFailed, ValidationError

log = logging.getLogger(__name__)

VOICES = ("juno", "mira")
DEFAULT_VOICE = "juno"
SAMPLE_RATE = 24000
CHANNELS = 1
BITS_PER_SAMPLE = 16


def float_to_pcm16(audio: np.ndarray) -> bytes:
    return (np.clip(audio, -1.0, 1.0) * 32767).round().astype("<i2").tobytes()


def pcm16_to_wav(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(CHANNELS)
        out.setsampwidth(BITS_PER_SAMPLE // 8)
        out.setframerate(sample_rate)
        out.writeframes(pcm)
    return buffer.getvalue()


class WoofEngine:
    """Runs Underdog Woof in-process.

    The model is pure numpy and blocks for seconds, so synthesis happens on a
    single worker thread (Woof also shares one global RNG, so it must not run
    concurrently). Each voice is loaded lazily on first use.
    """

    def __init__(self, model_dir: Path):
        self.model_dir = model_dir
        self._models: dict[str, object] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="woof")

    def _load(self, voice: str):
        model = self._models.get(voice)
        if model is not None:
            return model

        weights = self.model_dir / "woof_int8.npz"
        if not weights.is_file():
            raise ModelUnavailable(
                f"Underdog Woof weights not found at {weights}. Download them with: "
                f"hf download ConwayResearch/Underdog-Woof --local-dir {self.model_dir}"
            )

        if str(self.model_dir) not in sys.path:
            sys.path.insert(0, str(self.model_dir))
        try:
            from underdog_woof import Woof
        except ImportError as exc:
            raise ModelUnavailable(
                f"Could not import underdog_woof from {self.model_dir}: {exc}"
            ) from exc

        log.info("Loading Underdog Woof voice %s from %s", voice, self.model_dir)
        model = Woof(weights=str(weights), voice=voice)
        self._models[voice] = model
        return model

    def _synthesize(self, text: str, voice: str) -> bytes:
        model = self._load(voice)
        try:
            return float_to_pcm16(model(text))
        except Exception as exc:
            log.exception("Underdog Woof synthesis failed")
            raise SynthesisFailed(f"Speech synthesis failed: {exc}") from exc

    async def synthesize(self, text: str, voice: str = DEFAULT_VOICE) -> bytes:
        """Return 16-bit mono PCM at SAMPLE_RATE for `text`."""
        if voice not in VOICES:
            raise ValidationError(f"Unknown voice {voice!r}. Choose one of: {', '.join(VOICES)}.")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self._synthesize, text, voice)

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
