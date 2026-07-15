from pathlib import Path
import pytest
from pocket_reader.config import Settings


@pytest.fixture
def settings(tmp_path: Path):
    return Settings(tmp_path, tmp_path / "static", "http://tts.test/tts", 1000, 1024, False, 2.0)
