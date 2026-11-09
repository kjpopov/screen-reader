# Screen Reader

A screen reader front end for [Underdog Woof](https://huggingface.co/ConwayResearch/Underdog-Woof),
a small English TTS model that runs on CPU with numpy only.
Paste text, pick a voice, and watch it highlight word-by-word in a large-font
reading pane while it's read aloud — with a downloadable WAV once it's done.

## How word-follow sync works

Woof doesn't return word-level timestamps. This app compensates with two layers, both driven over a WebSocket
(`/api/tts/ws`) instead of a plain HTTP stream:

1. **Sentence-chunked synthesis (live tier).** The server splits your text
   into sentences and synthesizes each one as its own request, so it knows
   the *real, measured* duration of every sentence as it streams back — not
   a guess. Word position within a sentence is interpolated by character
   length. This drives highlighting the moment audio starts playing.
2. **Forced alignment (precise tier).** Once the full clip is generated,
   the server runs it through `torchaudio`'s `MMS_FA` CTC forced aligner
   against your exact input text, producing true per-word start/end
   timestamps. As soon as those arrive (usually a few seconds after audio
   finishes), highlighting snaps to frame-accurate sync — live if you're
   still listening, or for replay/scrubbing afterwards.

If torch/torchaudio aren't installed, or alignment fails for any reason, the
app degrades gracefully to tier 1 only — nothing breaks, sync is just less
precise.

## Setup

```bash
cd screen-reader

# Create and activate a virtual environment (Python 3.12 recommended; 3.13 works)
python3.12 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

# Upgrade pip first, before installing the requirements
python -m pip install --upgrade pip

pip install -r requirements.txt
pip install huggingface_hub   # provides the `hf` CLI

# Download the model (~41 MB, both voices) next to the app
hf download ConwayResearch/Underdog-Woof --local-dir underdog-woof

uvicorn server:app --port 7860 --reload
```

Then open **http://localhost:7860**.

Woof runs inside the server process (no separate TTS server). If the model lives
elsewhere, point the app at it:

```bash
WOOF_MODEL_DIR=~/models/underdog-woof uvicorn server:app --port 7860
```

Other settings (environment variables): `MAX_TEXT_CHARS` (default 20000),
`MAX_CONCURRENT_REQUESTS` (default 4; extra requests get HTTP 429 / a WebSocket
error), `QUEUE_TIMEOUT_SECONDS` (default 120), and the alignment settings below.

Voices are `juno` (default, faster) and `mira` (more accurate, slower). Each is
loaded on first use. Voice cloning is not supported by Woof, so the app offers
only these two voices.

### License

Underdog Woof is free for **non-commercial** use with credit; commercial use
needs a license from Underdog (license@conway.tech). You may not use its audio to
train other speech models. See the
[model license](https://huggingface.co/ConwayResearch/Underdog-Woof/blob/main/LICENSE).
The UI shows "Voice by Underdog Woof" linked to underdog.ai, as the license requires.

### About the forced-alignment dependency

`torch` + `torchaudio` are in `requirements.txt` for the precise-sync tier.
Alignment is **off by default**: install the packages and start the server with
`ALIGNMENT_ENABLED=1` to use it (`ALIGNMENT_TIMEOUT_SECONDS`, default 180, bounds a
job; on timeout the worker process is terminated). They're optional in practice — the app runs fine without them, just with
sentence-level pacing instead of word-perfect sync. Things worth knowing:

- **First run downloads ~1.2GB** (the `MMS_FA` model), cached by torch
  afterward. Runs on CPU fine, just takes a few seconds per generation.
- **No version pin needed.** torchaudio originally planned to remove the
  `forced_align`/`merge_tokens` API in 2.9 while migrating decode/encode
  to TorchCodec, but reversed course after user feedback and kept them
  ([tracking issue](https://github.com/pytorch/audio/issues/3902)). You
  may see a harmless deprecation `UserWarning` — that's expected.
- **Non-English text** gets a lightweight ASCII-folding pass (é→e, ñ→n,
  etc.) instead of proper [uroman](https://github.com/isi-nlp/uroman)
  romanization, since `MMS_FA` expects Latin-script input. This is good
  enough for accented French/German/Spanish/Italian/Portuguese text but
  isn't a full romanizer — a real uroman pass would improve accuracy
  further if this matters for your use case.
- **If a word can't be matched** (numbers, symbols, anything outside the
  aligner's character set), it's skipped in the alignment results —
  highlighting just holds on the previous word through that gap rather
  than jumping incorrectly.

> **Testing note:** the sentence-chunking + streaming protocol is covered by
> the test suite and was verified against the real Woof model. The
> forced-alignment inference follows torchaudio's official `MMS_FA` tutorial
> pattern but has not been runtime-tested yet.

## Notes

- Woof is English-only and has two built-in voices; voice cloning and
  custom voice URLs are not supported.
- Synthesis runs on a single worker thread inside the server (Woof shares a
  global RNG), so concurrent requests are queued.
- Nothing is persisted server-side; the generated audio only exists as an
  in-memory Blob in the browser until you hit download.
- The reading-speed slider adjusts *replay* speed only, using the browser's
  `preservesPitch` so speeding up doesn't turn the voice into a chipmunk.
  Live playback always runs at the voice's natural pace.