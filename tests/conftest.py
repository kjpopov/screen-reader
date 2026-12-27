import pytest

from screen_reader.config import Settings


@pytest.fixture
def settings(tmp_path):
    return Settings(static_dir=tmp_path / "static", max_text_chars=1000)
