from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Settings:
    base_dir: Path
    static_dir: Path
    woof_model_dir: Path
    max_text_chars: int
    alignment_enabled: bool
    alignment_timeout_seconds: float

    @classmethod
    def from_env(cls) -> "Settings":
        base_dir = Path(__file__).resolve().parent.parent
        return cls(
            base_dir=base_dir,
            static_dir=base_dir / "static",
            woof_model_dir=Path(os.getenv("WOOF_MODEL_DIR", str(base_dir / "underdog-woof"))).expanduser(),
            max_text_chars=int(os.getenv("MAX_TEXT_CHARS", "20000")),
            # Disabled by default because the MMS_FA model is large. When enabled,
            # it is loaded in a child process so an OOM/SIGKILL cannot kill uvicorn.
            alignment_enabled=os.getenv("ALIGNMENT_ENABLED", "0").lower() in {"1", "true", "yes"},
            alignment_timeout_seconds=float(os.getenv("ALIGNMENT_TIMEOUT_SECONDS", "180")),
        )
