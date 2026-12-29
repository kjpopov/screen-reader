"""Exercise a runtime-only wheel installation with python -I, without weights."""

import sys
from importlib.metadata import distribution, version
from pathlib import Path
from tempfile import TemporaryDirectory

import kittencpp

from screen_reader.app import app

package = distribution("screen-reader")
assert package.metadata["License-Expression"] == "MIT OR Apache-2.0"
assert set(package.metadata.get_all("License-File")) == {
    "LICENSE-MIT",
    "LICENSE-APACHE",
}
static = app.state.settings.static_dir
assert static.is_relative_to(Path(sys.prefix).resolve()), static
source = Path(__file__).resolve().parents[1] / "screen_reader" / "static"
for asset in source.iterdir():
    if asset.is_file():
        assert (static / asset.name).read_bytes() == asset.read_bytes(), asset.name
assert app.url_path_for("index") == "/"
assert app.url_path_for("static", path="app.js") == "/static/app.js"
assert app.url_path_for("tts") == "/api/tts"
assert app.url_path_for("tts_ws") == "/api/tts/ws"
assert app.url_path_for("voices") == "/api/voices"

# An empty bundle must reach the native model loader, even on CI without weights.
assert version("kittencpp") == "0.1.1"
with TemporaryDirectory() as empty:
    try:
        with kittencpp.Engine("@mini:" + empty):
            raise AssertionError("Empty model bundle accepted")
    except kittencpp.KittenError as exc:
        assert str(exc) == "Cannot load speech model", exc
print("Installed wheel: licenses, browser assets, API routes and native engine OK")
