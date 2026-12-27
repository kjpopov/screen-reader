from __future__ import annotations

import asyncio
import io
import logging
import sys
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from .errors import ModelUnavailable, Overloaded, SynthesisFailed, ValidationError
from .text import wrap_words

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


MAX_PIECE_CHARS = 200

MSG_MODEL_UNAVAILABLE = "Speech model unavailable."
MSG_SYNTHESIS_FAILED = "Speech synthesis failed."
MSG_OVERLOADED = "Server is busy. Please try again shortly."


class Admission:
    """Bound the number of requests waiting for or using a synthesis worker."""

    def __init__(self, max_requests: int, queue_timeout: float):
        self.max_requests = max_requests
        self.queue_timeout = queue_timeout
        self._active = 0

    @contextmanager
    def admit(self):
        """Reserve a request slot or raise Overloaded. Call from the event loop thread."""
        if self._active >= self.max_requests:
            raise Overloaded(MSG_OVERLOADED)
        self._active += 1
        try:
            yield
        finally:
            self._active -= 1


class WoofEngine(Admission):
    """Runs Underdog Woof in-process.

    The model is pure numpy and blocks for seconds, so synthesis happens on a
    single worker thread (Woof also shares one global RNG, so it must not run
    concurrently). Each voice is loaded lazily on first use.

    Admission is bounded: `admit()` limits the number of requests that may be
    waiting for or using the worker, and jobs that sit in the queue longer than
    `queue_timeout` are dropped without running.
    """

    voices = VOICES
    default_voice = DEFAULT_VOICE

    def __init__(self, model_dir: Path, max_requests: int = 4, queue_timeout: float = 120.0):
        super().__init__(max_requests, queue_timeout)
        self.model_dir = model_dir
        self._models: dict[str, object] = {}
        self._load_lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="woof")

    def _load(self, voice: str):
        with self._load_lock:
            model = self._models.get(voice)
            if model is not None:
                return model

            weights = self.model_dir / "woof_int8.npz"
            if not weights.is_file():
                log.error(
                    "Underdog Woof weights not found at %s. Download them with: "
                    "hf download ConwayResearch/Underdog-Woof --local-dir %s",
                    weights,
                    self.model_dir,
                )
                raise ModelUnavailable(MSG_MODEL_UNAVAILABLE)

            if str(self.model_dir) not in sys.path:
                sys.path.insert(0, str(self.model_dir))
            try:
                from underdog_woof import Woof
            except ImportError as exc:
                log.error("Could not import underdog_woof from %s: %s", self.model_dir, exc)
                raise ModelUnavailable(MSG_MODEL_UNAVAILABLE) from exc

            log.info("Loading Underdog Woof voice %s from %s", voice, self.model_dir)
            try:
                model = Woof(weights=str(weights), voice=voice)
            except Exception as exc:
                log.exception("Could not load Underdog Woof voice %s", voice)
                raise ModelUnavailable(MSG_MODEL_UNAVAILABLE) from exc
            self._models[voice] = model
            return model

    @staticmethod
    def _model_inputs(model, text: str) -> list[str]:
        """Return the strings to feed the model.

        Woof normalizes and splits text itself but has no hard fallback for long
        runs without punctuation, which overflow its context window. When any
        normalized piece is too long, re-wrap it on whitespace.
        """
        norm = getattr(model, "norm", None)
        normalized = norm(text) if norm is not None else text
        try:
            from underdog_woof.textsplit import split_text
            pieces = split_text(normalized) or [normalized]
        except ImportError:
            pieces = [normalized]
        if all(len(piece) <= MAX_PIECE_CHARS for piece in pieces):
            return [text]
        inputs: list[str] = []
        for piece in pieces:
            inputs.extend(wrap_words(piece, MAX_PIECE_CHARS) if len(piece) > MAX_PIECE_CHARS else [piece])
        return inputs

    def _synthesize(self, text: str, voice: str, deadline: float) -> bytes:
        if time.monotonic() > deadline:
            raise Overloaded(MSG_OVERLOADED)
        model = self._load(voice)
        try:
            audio = [model(chunk) for chunk in self._model_inputs(model, text)]
            return float_to_pcm16(audio[0] if len(audio) == 1 else np.concatenate(audio))
        except Exception as exc:
            log.exception("Underdog Woof synthesis failed")
            raise SynthesisFailed(MSG_SYNTHESIS_FAILED) from exc

    async def synthesize(self, text: str, voice: str = DEFAULT_VOICE) -> bytes:
        """Return 16-bit mono PCM at SAMPLE_RATE for `text`."""
        if voice not in VOICES:
            raise ValidationError(f"Unknown voice {voice!r}. Choose one of: {', '.join(VOICES)}.")
        deadline = time.monotonic() + self.queue_timeout
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self._synthesize, text, voice, deadline)

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
