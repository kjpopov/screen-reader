"use strict";

/* ============================================================
   Pocket Reader — frontend
   ------------------------------------------------------------
   Flow:
   1. POST /api/tts, read the response body as a stream.
   2. Feed chunks into a StreamingPlayer (Web Audio API) for
      immediate low-latency playback, matching pocket-tts's own
      "first audio in ~0.1s" behaviour.
   3. While that plays, drive word highlighting with a paced
      estimate (words-per-minute, scaled by the speed slider) —
      there's no word-level alignment data from the server.
   4. Once the stream ends, assemble the collected chunks into a
      Blob and wire it to the hidden <audio> element. We do NOT
      autoplay it — the StreamingPlayer is usually still playing
      (generation is much faster than the audio is long).
   5. Once the StreamingPlayer finishes *all* scheduled audio,
      hand control over to the <audio> element for replay/seek,
      with highlighting now driven precisely by currentTime/duration.
   ============================================================ */

// ---------- DOM ----------
const workspace = document.getElementById("workspace");
const sidebarToggle = document.getElementById("sidebar-toggle");

const form = document.getElementById("config-form");
const textInput = document.getElementById("text-input");
const wordCountEl = document.getElementById("word-count");
const charCountEl = document.getElementById("char-count");

const voiceTabs = document.getElementById("voice-tabs");
const voiceSelect = document.getElementById("voice-select");
const voiceUrlInput = document.getElementById("voice-url");
const voiceFileInput = document.getElementById("voice-file");
const fileDropLabel = document.getElementById("file-drop-label");

const speedSlider = document.getElementById("speed-slider");
const speedValueEl = document.getElementById("speed-value");

const generateBtn = document.getElementById("generate-btn");
const stopBtn = document.getElementById("stop-btn");
const formError = document.getElementById("form-error");

const readerEmpty = document.getElementById("reader-empty");
const readerLines = document.getElementById("reader-lines");

const statusDot = document.getElementById("status-dot");
const statusText = document.getElementById("status-text");
const statusStats = document.getElementById("status-stats");

const playBtn = document.getElementById("play-btn");
const playIcon = document.getElementById("play-icon");
const pauseIcon = document.getElementById("pause-icon");
const timeDisplay = document.getElementById("time-display");
const seekSlider = document.getElementById("seek-slider");
const downloadLink = document.getElementById("download-link");
const finalAudio = document.getElementById("final-audio");

// ---------- State ----------
let wordSpans = [];
let activeSpan = null;
let currentSpeed = 1.0;
let activeTab = "builtin";
let abortController = null;
let player = null;
let objectUrl = null;
let estimateRafId = null;
let estimateStartTs = null;
let generating = false;
let scrubbing = false;

// ============================================================
// Sidebar collapse
// ============================================================

sidebarToggle.addEventListener("click", () => {
  const collapsed = workspace.classList.toggle("collapsed");
  sidebarToggle.setAttribute("aria-expanded", String(!collapsed));
  sidebarToggle.setAttribute("aria-label", collapsed ? "Expand sidebar" : "Collapse sidebar");
});

// ============================================================
// Init
// ============================================================

async function loadVoices() {
  try {
    const res = await fetch("/api/voices");
    const data = await res.json();
    voiceSelect.innerHTML = "";
    for (const v of data.voices) {
      const opt = document.createElement("option");
      opt.value = v;
      opt.textContent = v;
      voiceSelect.appendChild(opt);
    }
  } catch {
    voiceSelect.innerHTML = '<option value="">(could not load voices)</option>';
  }
}
loadVoices();

// ============================================================
// Sidebar interactivity
// ============================================================

textInput.addEventListener("input", () => {
  const text = textInput.value;
  const words = text.trim().length ? text.trim().split(/\s+/) : [];
  wordCountEl.textContent = `${words.length} word${words.length === 1 ? "" : "s"}`;
  charCountEl.textContent = `${text.length} chars`;
});

voiceTabs.addEventListener("click", (e) => {
  const btn = e.target.closest(".tab");
  if (!btn) return;
  activeTab = btn.dataset.tab;
  for (const t of voiceTabs.querySelectorAll(".tab")) {
    t.classList.toggle("active", t === btn);
  }
  for (const panel of document.querySelectorAll(".tab-panel")) {
    panel.hidden = panel.dataset.panel !== activeTab;
  }
});

voiceFileInput.addEventListener("change", () => {
  const f = voiceFileInput.files[0];
  fileDropLabel.textContent = f ? f.name : "choose a .wav sample to clone";
});

function updateSpeedLabel() {
  speedValueEl.textContent = `${currentSpeed.toFixed(2)}\u00d7`;
}

speedSlider.addEventListener("input", () => {
  currentSpeed = parseFloat(speedSlider.value);
  updateSpeedLabel();
  if (finalAudio.src) finalAudio.playbackRate = currentSpeed;
});
updateSpeedLabel();

function setPreservesPitch(el, value) {
  el.preservesPitch = value;
  el.mozPreservesPitch = value;
  el.webkitPreservesPitch = value;
}
setPreservesPitch(finalAudio, true);

// ============================================================
// Reader pane rendering
// ============================================================

function renderReader(text) {
  readerLines.innerHTML = "";
  wordSpans = [];
  activeSpan = null;

  const paragraphs = text.split(/\n+/).map((p) => p.trim()).filter(Boolean);

  paragraphs.forEach((para, pIdx) => {
    const row = document.createElement("div");
    row.className = "reader-line";

    const gutter = document.createElement("span");
    gutter.className = "line-num";
    gutter.textContent = String(pIdx + 1);

    const content = document.createElement("span");
    content.className = "line-content";

    para.split(/\s+/).filter(Boolean).forEach((w) => {
      const span = document.createElement("span");
      span.className = "word";
      span.textContent = w;
      content.appendChild(span);
      content.appendChild(document.createTextNode(" "));
      wordSpans.push(span);
    });

    row.appendChild(gutter);
    row.appendChild(content);
    readerLines.appendChild(row);
  });

  readerEmpty.style.display = paragraphs.length ? "none" : "";
  readerLines.classList.toggle("visible", paragraphs.length > 0);
}

function highlightWord(idx) {
  if (idx < 0 || idx >= wordSpans.length) return;
  if (activeSpan) {
    activeSpan.classList.remove("active");
    activeSpan.classList.add("read");
  }
  const span = wordSpans[idx];
  span.classList.add("active");
  activeSpan = span;
  span.scrollIntoView({ block: "center", behavior: "smooth" });
}

function clearHighlight() {
  for (const s of wordSpans) s.classList.remove("active", "read");
  activeSpan = null;
}

// ============================================================
// Status bar helpers
// ============================================================

function setStatus(text, mode) {
  statusText.textContent = text;
  statusDot.className = "status-dot" + (mode ? ` ${mode}` : "");
}

function setStats(text) {
  statusStats.textContent = text ? `\u00b7 ${text}` : "";
}

function formatTime(sec) {
  if (!isFinite(sec) || sec < 0) sec = 0;
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

// ============================================================
// Estimated (live) word-follow pacing
// ============================================================

function startEstimateHighlight() {
  // Natural speaking pace of the voice itself (words per second of
  // generated audio) — this is now decoupled from the speed slider,
  // since live playback always runs at the voice's natural pitch/speed.
  const wordsPerSecond = 155 / 60;
  estimateStartTs = performance.now();

  function tick() {
    const elapsedWallSec = (performance.now() - estimateStartTs) / 1000;
    // Never let the highlight run ahead of audio that's actually been
    // synthesized and scheduled yet — this is what caused it to feel
    // random when generation briefly lagged behind the wall clock.
    const availableAudioSec = player ? player.audioSecondsScheduled : 0;
    const safeElapsedSec = Math.min(elapsedWallSec, availableAudioSec);

    let idx = Math.floor(safeElapsedSec * wordsPerSecond);
    if (idx >= wordSpans.length) idx = wordSpans.length - 1;
    if (idx >= 0) highlightWord(idx);
    estimateRafId = requestAnimationFrame(tick);
  }
  estimateRafId = requestAnimationFrame(tick);
}

function stopEstimateHighlight() {
  if (estimateRafId) cancelAnimationFrame(estimateRafId);
  estimateRafId = null;
}

// ============================================================
// StreamingPlayer — low-latency WAV chunk player (Web Audio API)
// ============================================================

class StreamingPlayer {
  constructor() {
    this.audioContext = new (window.AudioContext || window.webkitAudioContext)();
    this.sampleRate = 0;
    this.numChannels = 0;
    this.bitsPerSample = 16;
    this.headerParsed = false;
    this.headerBuffer = new Uint8Array(44);
    this.headerBytesReceived = 0;
    this.pcmData = new Uint8Array(0);
    this.minBufferSize = 16384;
    this.nextStartTime = 0;
    this.pendingSources = 0;
    this.streamEnded = false;
    this.firstAudioFired = false;
    this.onFirstAudio = null;
    this.onAllPlaybackComplete = null;
    this.stopped = false;
    // Real seconds of audio actually decoded & scheduled so far. Always
    // plays back at the voice's natural rate — no pitch/speed distortion —
    // so this is also true wall-clock playback duration.
    this.audioSecondsScheduled = 0;
  }

  push(chunk) {
    if (this.stopped) return;
    if (!this.headerParsed) {
      const need = 44 - this.headerBytesReceived;
      const take = Math.min(need, chunk.length);
      this.headerBuffer.set(chunk.subarray(0, take), this.headerBytesReceived);
      this.headerBytesReceived += take;
      const rest = chunk.subarray(take);
      if (this.headerBytesReceived === 44) {
        this._parseHeader();
        this.headerParsed = true;
        if (rest.length) this._appendPcm(rest);
      }
    } else {
      this._appendPcm(chunk);
    }
    this._tryPlay(false);
  }

  finish() {
    if (this.stopped) return;
    this._tryPlay(true);
    this.streamEnded = true;
    this._maybeComplete();
  }

  stop() {
    this.stopped = true;
    stopEstimateHighlight();
    try {
      this.audioContext.close();
    } catch {}
  }

  _parseHeader() {
    const view = new DataView(this.headerBuffer.buffer);
    this.numChannels = view.getUint16(22, true) || 1;
    this.sampleRate = view.getUint32(24, true) || 24000;
    this.bitsPerSample = view.getUint16(34, true) || 16;
  }

  _appendPcm(chunk) {
    const merged = new Uint8Array(this.pcmData.length + chunk.length);
    merged.set(this.pcmData, 0);
    merged.set(chunk, this.pcmData.length);
    this.pcmData = merged;
  }

  _tryPlay(force) {
    if (!this.headerParsed || this.stopped) return;
    const bytesPerSample = this.bitsPerSample / 8;
    const frameSize = bytesPerSample * this.numChannels;

    while (true) {
      const hasEnough = this.pcmData.length >= this.minBufferSize;
      if (!hasEnough && !(force && this.pcmData.length > 0)) break;

      let usableLen = this.pcmData.length - (this.pcmData.length % frameSize);
      if (usableLen <= 0) break;

      const chunkBytes = this.pcmData.subarray(0, usableLen);
      this.pcmData = this.pcmData.slice(usableLen);

      const frames = usableLen / frameSize;
      const view = new DataView(chunkBytes.buffer, chunkBytes.byteOffset, chunkBytes.byteLength);
      const buffer = this.audioContext.createBuffer(this.numChannels, frames, this.sampleRate);

      for (let ch = 0; ch < this.numChannels; ch++) {
        const channelData = buffer.getChannelData(ch);
        for (let i = 0; i < frames; i++) {
          const sampleIndex = (i * this.numChannels + ch) * bytesPerSample;
          const int16 = view.getInt16(sampleIndex, true);
          channelData[i] = int16 / 32768;
        }
      }

      const source = this.audioContext.createBufferSource();
      source.buffer = buffer;
      source.connect(this.audioContext.destination);

      const startAt = Math.max(this.audioContext.currentTime, this.nextStartTime);
      const duration = frames / this.sampleRate;
      this.nextStartTime = startAt + duration;
      this.audioSecondsScheduled += duration;

      this.pendingSources++;
      source.onended = () => {
        this.pendingSources--;
        this._maybeComplete();
      };
      source.start(startAt);

      if (!this.firstAudioFired) {
        this.firstAudioFired = true;
        if (this.onFirstAudio) this.onFirstAudio();
      }

      if (force) break; // remainder fully flushed in one shot
    }
  }

  _maybeComplete() {
    if (
      this.streamEnded &&
      this.pendingSources === 0 &&
      this.pcmData.length === 0 &&
      this.onAllPlaybackComplete
    ) {
      this.onAllPlaybackComplete();
    }
  }
}

// ============================================================
// Generation flow
// ============================================================

form.addEventListener("submit", (e) => {
  e.preventDefault();
  generate();
});

stopBtn.addEventListener("click", () => {
  cancelGeneration("Cancelled");
});

function showError(msg) {
  formError.textContent = msg;
  formError.hidden = false;
}
function clearError() {
  formError.hidden = true;
  formError.textContent = "";
}

function resetForNewRun() {
  clearError();
  stopEstimateHighlight();
  if (player) {
    player.stop();
    player = null;
  }
  if (objectUrl) {
    URL.revokeObjectURL(objectUrl);
    objectUrl = null;
  }
  finalAudio.pause();
  finalAudio.removeAttribute("src");
  finalAudio.load();
  clearHighlight();

  playBtn.disabled = true;
  seekSlider.disabled = true;
  seekSlider.value = 0;
  downloadLink.setAttribute("aria-disabled", "true");
  downloadLink.removeAttribute("href");
  timeDisplay.textContent = "0:00 / 0:00";
  setPlayIcon(false);
  setStats("");
}

function setUiGenerating(isGenerating) {
  generating = isGenerating;
  generateBtn.hidden = isGenerating;
  stopBtn.hidden = !isGenerating;
  textInput.disabled = isGenerating;
}

async function generate() {
  const text = textInput.value.trim();
  if (!text) {
    showError("Paste some text first.");
    return;
  }

  resetForNewRun();
  renderReader(text);
  setUiGenerating(true);
  setStatus("Generating\u2026", "busy");

  const formData = new FormData();
  formData.append("text", text);
  if (activeTab === "builtin" && voiceSelect.value) {
    formData.append("voice_url", voiceSelect.value);
  } else if (activeTab === "url" && voiceUrlInput.value.trim()) {
    formData.append("voice_url", voiceUrlInput.value.trim());
  } else if (activeTab === "upload" && voiceFileInput.files[0]) {
    formData.append("voice_wav", voiceFileInput.files[0]);
  }

  abortController = new AbortController();
  player = new StreamingPlayer();

  const genStart = performance.now();
  let firstAudioTime = null;

  player.onFirstAudio = () => {
    firstAudioTime = (performance.now() - genStart) / 1000;
    setStatus("Playing (live)", "playing");
    startEstimateHighlight();
  };

  player.onAllPlaybackComplete = () => {
    stopEstimateHighlight();
    if (wordSpans.length) highlightWord(wordSpans.length - 1);
    finishRun();
  };

  try {
    const res = await fetch("/api/tts", {
      method: "POST",
      body: formData,
      signal: abortController.signal,
    });

    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || `Server returned ${res.status}`);
    }

    const reader = res.body.getReader();
    const chunks = [];

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      chunks.push(value);
      player.push(value);
    }

    player.finish();
    const totalTime = (performance.now() - genStart) / 1000;

    const blob = new Blob(chunks, { type: "audio/wav" });
    objectUrl = URL.createObjectURL(blob);
    finalAudio.src = objectUrl;
    setPreservesPitch(finalAudio, true);
    finalAudio.playbackRate = currentSpeed;
    downloadLink.href = objectUrl;
    downloadLink.setAttribute("aria-disabled", "false");

    finalAudio.addEventListener(
      "loadedmetadata",
      () => {
        const duration = finalAudio.duration;
        const ratio = duration > 0 && totalTime > 0 ? duration / totalTime : null;
        const parts = [];
        if (firstAudioTime !== null) parts.push(`first audio ${firstAudioTime.toFixed(2)}s`);
        parts.push(`total ${totalTime.toFixed(2)}s`);
        if (ratio) parts.push(`${ratio.toFixed(1)}\u00d7 faster than real-time`);
        setStats(parts.join(" \u00b7 "));
        timeDisplay.textContent = `0:00 / ${formatTime(duration)}`;
      },
      { once: true }
    );
  } catch (err) {
    if (err.name === "AbortError") return;
    stopEstimateHighlight();
    if (player) player.stop();
    setStatus("Error", "error");
    showError(err.message || "Something went wrong.");
    setUiGenerating(false);
    return;
  }

  setUiGenerating(false);
}

function cancelGeneration(reason) {
  if (abortController) abortController.abort();
  if (player) player.stop();
  stopEstimateHighlight();
  setUiGenerating(false);
  setStatus(reason, null);
}

function finishRun() {
  setUiGenerating(false);
  setStatus("Finished \u2014 ready to replay", null);
  playBtn.disabled = false;
  seekSlider.disabled = false;
  wireFinalAudioControls();
}

// ============================================================
// Final <audio> transport controls (replay / seek / precise sync)
// ============================================================

let controlsWired = false;

function setPlayIcon(isPlaying) {
  playIcon.hidden = isPlaying;
  pauseIcon.hidden = !isPlaying;
}

function wireFinalAudioControls() {
  if (controlsWired) return;
  controlsWired = true;

  playBtn.addEventListener("click", () => {
    if (finalAudio.paused) {
      finalAudio.play();
    } else {
      finalAudio.pause();
    }
  });

  finalAudio.addEventListener("play", () => {
    setPlayIcon(true);
    setStatus("Playing", "playing");
  });
  finalAudio.addEventListener("pause", () => {
    setPlayIcon(false);
    if (!finalAudio.ended) setStatus("Paused", null);
  });
  finalAudio.addEventListener("ended", () => {
    setPlayIcon(false);
    setStatus("Finished \u2014 ready to replay", null);
  });

  finalAudio.addEventListener("timeupdate", () => {
    if (!finalAudio.duration) return;
    timeDisplay.textContent = `${formatTime(finalAudio.currentTime)} / ${formatTime(finalAudio.duration)}`;
    if (!scrubbing) {
      seekSlider.value = Math.round((finalAudio.currentTime / finalAudio.duration) * 1000);
    }
    const idx = Math.min(
      wordSpans.length - 1,
      Math.floor((finalAudio.currentTime / finalAudio.duration) * wordSpans.length)
    );
    highlightWord(idx);
  });

  seekSlider.addEventListener("input", () => {
    scrubbing = true;
    if (!finalAudio.duration) return;
    const frac = seekSlider.value / 1000;
    finalAudio.currentTime = frac * finalAudio.duration;
    timeDisplay.textContent = `${formatTime(finalAudio.currentTime)} / ${formatTime(finalAudio.duration)}`;
    const idx = Math.min(wordSpans.length - 1, Math.floor(frac * wordSpans.length));
    highlightWord(idx);
  });
  seekSlider.addEventListener("change", () => {
    scrubbing = false;
  });
}