from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent


def _default_model_dir() -> Path:
    # Prefer a checkout-local model directory; fall back to the working
    # directory so installed (non-editable) copies still have a sensible default.
    checkout = PACKAGE_DIR.parent / "underdog-woof"
    return checkout if checkout.is_dir() else Path.cwd() / "underdog-woof"


@dataclass(frozen=True, slots=True)
class Settings:
    base_dir: Path
    static_dir: Path
    woof_model_dir: Path
    max_text_chars: int
    alignment_enabled: bool
    alignment_timeout_seconds: float
    max_concurrent_requests: int = 4
    queue_timeout_seconds: float = 120.0
    tts_backend: str = "woof"
    kitten_model_dir: str = "@mini"

    @classmethod
    def from_env(cls) -> Settings:
        bundle = os.getenv("KITTEN_MODEL_DIR")
        return cls(
            base_dir=PACKAGE_DIR.parent,
            static_dir=PACKAGE_DIR / "static",
            woof_model_dir=Path(os.getenv("WOOF_MODEL_DIR", str(_default_model_dir()))).expanduser(),
            max_text_chars=int(os.getenv("MAX_TEXT_CHARS", "20000")),
            # Disabled by default because the MMS_FA model is large. When enabled,
            # it is loaded in a child process so an OOM/SIGKILL cannot kill uvicorn.
            alignment_enabled=os.getenv("ALIGNMENT_ENABLED", "0").lower() in {"1", "true", "yes"},
            alignment_timeout_seconds=float(os.getenv("ALIGNMENT_TIMEOUT_SECONDS", "180")),
            max_concurrent_requests=int(os.getenv("MAX_CONCURRENT_REQUESTS", "4")),
            queue_timeout_seconds=float(os.getenv("QUEUE_TIMEOUT_SECONDS", "120")),
            tts_backend=os.getenv("TTS_BACKEND", "woof").strip().lower(),
            kitten_model_dir=f"@mini:{Path(bundle).expanduser().resolve()}" if bundle else "@mini",
        )
