from pathlib import Path
import pytest
from screen_reader.config import Settings


@pytest.fixture
def settings(tmp_path: Path):
    return Settings(tmp_path, tmp_path / "static", tmp_path / "woof", 1000, False, 2.0)
