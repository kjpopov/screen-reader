from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Settings:
    static_dir: Path = Path(__file__).resolve().parent / "static"
    max_text_chars: int = 20000
    max_concurrent_requests: int = 4
    queue_timeout_seconds: float = 120.0
    kitten_model_dir: str = "@mini"

    @classmethod
    def from_env(cls) -> Settings:
        bundle = os.getenv("KITTEN_MODEL_DIR")
        return cls(
            max_text_chars=int(os.getenv("MAX_TEXT_CHARS", "20000")),
            max_concurrent_requests=int(os.getenv("MAX_CONCURRENT_REQUESTS", "4")),
            queue_timeout_seconds=float(os.getenv("QUEUE_TIMEOUT_SECONDS", "120")),
            kitten_model_dir=f"@mini:{Path(bundle).expanduser().resolve()}"
            if bundle
            else "@mini",
        )
