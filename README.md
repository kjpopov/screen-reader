# Screen Reader

[![CI](https://github.com/kjpopov/screen-reader/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/kjpopov/screen-reader/actions/workflows/ci.yml) [![License: MIT or Apache-2.0](https://img.shields.io/badge/license-MIT%20OR%20Apache--2.0-blue)](#license)

**Listen to your documents as you read.** Choose from 11 English voices, follow each highlighted word and save a WAV for later. [Hear three voices in the interactive demo](https://kjpopov.github.io/kittencpp/).

Read English text and Markdown aloud locally with [kittencpp](https://github.com/kjpopov/kittencpp). Paste a document, choose a voice and select **Generate & read**. The reader highlights the original text using model timings, including phrases like `$12.50` and `3.5 kg`.

- Select **Preview** to hear a short sample of the selected voice. It pauses replay and leaves your text, recording and replay position intact. Samples are reused until you reload the page.
- Choose mono, sans serif or serif, set the font size from 16 to 48 px, and adjust line spacing. **Reset** restores the typography defaults. Collapse the sidebar for more reading space.
- Click a word in a completed recording to replay from there without generating new audio.
- Click during generation or before the start of a resumed recording to stop and read from that position. **Download** saves the current recording, which then contains only the selected suffix.
- The speed slider adjusts replay. Live speech and previews play at the voice’s natural speed.

The browser remembers your voice, replay speed and typography when local storage is available. The app keeps documents and audio out of local storage. Fonts come from your device.

Live reading starts sooner by skipping up to half a second of leading quiet in the first buffer. It keeps 50 ms before the earlier of the first detected signal and the model’s first word. Replay and downloads retain the complete recording.

## Run locally

Use **Python 3.10–3.15** and [uv](https://docs.astral.sh/uv/getting-started/installation/) on Apple Silicon (macOS 14+) or Linux x86-64 (glibc 2.39+, including Ubuntu 24.04). Installation downloads the matching [kittencpp v0.1.1](https://github.com/kjpopov/kittencpp/releases/tag/v0.1.1) wheel and verifies its SHA-256. It includes the native engine and ONNX Runtime.

### 1. Install the reader

```sh
git clone https://github.com/kjpopov/screen-reader.git
cd screen-reader
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
```

### 2. Prepare the English voices once

Already have a verified Mini bundle from kittencpp v0.1.0 or later? Reuse it and skip to step 3. Otherwise, install the [build prerequisites](https://github.com/kjpopov/kittencpp/blob/v0.1.1/docs/build.md#prerequisites) and run these commands from `screen-reader`:

```sh
git clone --branch v0.1.1 --depth 1 https://github.com/kjpopov/kittencpp.git ../kittencpp
(cd ../kittencpp && ./check.sh release)
```

This builds and verifies the separate [Kitten TTS 2 Mini](https://huggingface.co/KittenML/kitten-tts-2-mini) bundle, including the English grammar and pronunciation data. The initial setup needs network access.

### 3. Start reading

```sh
KITTEN_MODEL_DIR=../kittencpp/build-check/model .venv/bin/uvicorn screen_reader.app:app --host 127.0.0.1 --port 7860
```

Open **[127.0.0.1:7860](http://127.0.0.1:7860)**. Try `🍏 Café. Pay **$12.50** now.` with Eleanor. Click the price to hear the entire amount again.

The reader runs offline after setup. Text and audio travel between your browser and the local server. Keep it bound to loopback: the API has no authentication. To use a different bundle, set `KITTEN_MODEL_DIR` to its directory or omit it for the [account cache](https://github.com/kjpopov/kittencpp/blob/v0.1.1/docs/build.md#offline-model-discovery).

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `KITTEN_MODEL_DIR` | Account cache | Directory containing the verified Mini bundle |
| `MAX_TEXT_CHARS` | `20000` | Maximum document length; the native limit is also 1 MiB of UTF-8 |
| `MAX_CONCURRENT_REQUESTS` | `4` | Total active and queued requests on one synthesis worker |
| `QUEUE_TIMEOUT_SECONDS` | `120` | Maximum wait before the worker starts a request |
| `LOG_LEVEL` | `INFO` | Application log level |

## API

- `GET /api/voices` lists installed voices and the default (Eleanor when available).
- `POST /api/tts` accepts form fields `text` and optional `voice` and returns a 24 kHz mono PCM16 WAV.
- `WS /api/tts/ws` accepts one JSON object with `text`, optional `voice` and optional `resumeByte` (a UTF-8 byte offset into the original document). Close the socket to cancel.

The stream starts with `format`. Each `chunk` message precedes one binary PCM16 little-endian message. Word ranges `[beginByte, endByte)` refer to the original UTF-8 text. Add the chunk’s `sampleOffset` to `[beginSample, endSample)` for positions in the current recording. A resumed recording starts at sample zero. The server sends `audio_done` and `done` on success, or `error` on failure.

## Development

Use Node.js 26.7 or later and the Python environment from step 1. Tests use a simulated speech model, so you can run them without downloading voices.

```sh
uv pip install --python .venv/bin/python -e '.[test]'
.venv/bin/python -m pytest -q
node --test tests/*.test.mjs
```

For coverage, install Chrome and run:

```sh
uv pip install --python .venv/bin/python -e '.[test,coverage]'
.venv/bin/python tests/check_coverage.py
```

The browser test plays simulated speech offline. It checks highlighting, seeking, cancellation, replay and the downloaded WAV. Set `BROWSER_CHANNEL=msedge` to use Edge instead of Chrome. Python and JavaScript must each reach 80% line coverage. On pull requests, neither may drop more than five percentage points from the base commit. To compare locally, pass the path to a base checkout as the script’s argument.

[GitHub Actions](https://github.com/kjpopov/screen-reader/actions/workflows/ci.yml) runs Python and JavaScript tests, Ruff, actionlint and CodeQL, then installs the built wheel in a clean environment. The `CI passed` check summarizes these jobs. Successful pushes to `main` also provide a reader wheel and `SHA256SUMS` for 14 days. The model is distributed separately.

## License

Dual-licensed under the [MIT License](LICENSE-MIT) or the [Apache License 2.0](LICENSE-APACHE), at your option. The [model and voices](https://huggingface.co/KittenML/kitten-tts-2-mini) have their own terms.
