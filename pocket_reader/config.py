from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Settings:
    base_dir: Path
    static_dir: Path
    pocket_tts_url: str
    max_text_chars: int
    max_voice_wav_bytes: int
    alignment_enabled: bool
    alignment_timeout_seconds: float

    @classmethod
    def from_env(cls) -> "Settings":
        base_dir = Path(__file__).resolve().parent.parent
        return cls(
            base_dir=base_dir,
            static_dir=base_dir / "static",
            pocket_tts_url=os.getenv("POCKET_TTS_URL", "http://localhost:8000/tts"),
            max_text_chars=int(os.getenv("MAX_TEXT_CHARS", "20000")),
            max_voice_wav_bytes=int(os.getenv("MAX_VOICE_WAV_BYTES", str(10 * 1024 * 1024))),
            # Disabled by default because the MMS_FA model is large. When enabled,
            # it is loaded in a child process so an OOM/SIGKILL cannot kill uvicorn.
            alignment_enabled=os.getenv("ALIGNMENT_ENABLED", "0").lower() in {"1", "true", "yes"},
            alignment_timeout_seconds=float(os.getenv("ALIGNMENT_TIMEOUT_SECONDS", "180")),
        )
