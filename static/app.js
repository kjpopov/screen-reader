"use strict";

/* ============================================================
   Pocket Reader — frontend
   ------------------------------------------------------------
   Flow (WebSocket /api/tts/ws):
   1. Send {text, voice...}. Server splits text into sentences,
      synthesizes each one, and streams back:
        - one "format" message (sample rate/channels/bits)
        - per sentence: a "sentence" metadata message (real
          measured duration, word range) followed by its raw
          PCM bytes
        - "audio_done" once all sentences are sent
        - "alignment": precise per-word timestamps from a
          forced aligner run against the finished clip
        - "done"
   2. PCM chunks feed a low-latency Web Audio player as they
      arrive, exactly like before.
   3. Word highlighting has two tiers:
        - Live tier: paced using each sentence's *real* duration
          (not a guess), interpolated within the sentence by
          character length.
        - Precise tier: once "alignment" arrives, highlighting
          snaps to frame-accurate timestamps — live or replay.
   4. Once the stream ends, PCM is reassembled into a proper WAV
      Blob (headers were stripped per-sentence to save bytes) for
      replay/seek/download, same dual-player handoff as before.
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
let ws = null;
let player = null;
let objectUrl = null;
let estimateRafId = null;
let estimateStartTs = null;
let generating = false;
let terminalReached = false;
let scrubbing = false;

// Sentence-level real-duration timeline (live pacing fallback/base layer).
let sentenceTimeline = [];
let cumulativeDuration = 0;

// Precise forced-alignment words (upgrades highlighting once available).
let alignmentWords = null;
let alignmentPointer = 0;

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
// Sidebar collapse
// ============================================================

sidebarToggle.addEventListener("click", () => {
  const collapsed = workspace.classList.toggle("collapsed");
  sidebarToggle.setAttribute("aria-expanded", String(!collapsed));
  sidebarToggle.setAttribute("aria-label", collapsed ? "Expand sidebar" : "Collapse sidebar");
});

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

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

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
// Word-timing sources
// ------------------------------------------------------------
// Two layers, both keyed by "seconds of audio elapsed":
//  - sentenceTimeline: built live as "sentence" messages arrive,
//    each with a *real* measured duration. Word position within
//    a sentence is interpolated by character length.
//  - alignmentWords: precise per-word start/end timestamps from
//    the forced aligner, arriving once the full clip is done.
//    Takes over as soon as it's available.
// ============================================================

function resetTimeline() {
  sentenceTimeline = [];
  cumulativeDuration = 0;
  alignmentWords = null;
  alignmentPointer = 0;
}

function addSentenceToTimeline(meta) {
  const words = meta.text.split(/\s+/).filter(Boolean);
  let offset = 0;
  const wordMeta = words.map((w) => {
    const entry = { charStart: offset };
    offset += w.length + 1;
    return entry;
  });
  sentenceTimeline.push({
    wordStart: meta.wordStart,
    wordCount: meta.wordCount,
    duration: meta.duration,
    cumulativeStart: cumulativeDuration,
    totalChars: Math.max(1, offset - 1),
    words: wordMeta,
  });
  cumulativeDuration += meta.duration;
}

function wordIndexFromSentenceTimeline(elapsedSec) {
  if (!sentenceTimeline.length) return 0;
  let seg = sentenceTimeline[sentenceTimeline.length - 1];
  for (const s of sentenceTimeline) {
    if (elapsedSec < s.cumulativeStart + s.duration) {
      seg = s;
      break;
    }
  }
  const intoSeg = Math.max(0, elapsedSec - seg.cumulativeStart);
  const frac = seg.duration > 0 ? Math.min(1, intoSeg / seg.duration) : 1;
  const targetChar = frac * seg.totalChars;

  let localIdx = 0;
  for (let i = 0; i < seg.words.length; i++) {
    if (seg.words[i].charStart <= targetChar) localIdx = i;
    else break;
  }
  return seg.wordStart + localIdx;
}

function wordIndexFromAlignment(elapsedSec) {
  if (!alignmentWords || !alignmentWords.length) return null;

  while (
    alignmentPointer < alignmentWords.length - 1 &&
    alignmentWords[alignmentPointer + 1].start <= elapsedSec
  ) {
    alignmentPointer++;
  }
  while (alignmentPointer > 0 && alignmentWords[alignmentPointer].start > elapsedSec) {
    alignmentPointer--;
  }
  return alignmentWords[alignmentPointer].wordIndex;
}

function getWordIndexForElapsed(elapsedSec) {
  const precise = wordIndexFromAlignment(elapsedSec);
  if (precise !== null) return precise;
  return wordIndexFromSentenceTimeline(elapsedSec);
}

// ============================================================
// Estimated (live) word-follow pacing
// ============================================================

function startEstimateHighlight() {
  estimateStartTs = performance.now();

  function tick() {
    const elapsedWallSec = (performance.now() - estimateStartTs) / 1000;
    // Never let the highlight run ahead of audio that's actually been
    // synthesized and scheduled yet.
    const availableAudioSec = player ? player.audioSecondsScheduled : 0;
    const safeElapsedSec = Math.min(elapsedWallSec, availableAudioSec);

    const idx = getWordIndexForElapsed(safeElapsedSec);
    if (idx !== null && idx >= 0) highlightWord(Math.min(idx, wordSpans.length - 1));
    estimateRafId = requestAnimationFrame(tick);
  }
  estimateRafId = requestAnimationFrame(tick);
}

function stopEstimateHighlight() {
  if (estimateRafId) cancelAnimationFrame(estimateRafId);
  estimateRafId = null;
}

// ============================================================
// StreamingPlayer — low-latency raw-PCM chunk player (Web Audio API)
// ============================================================

class StreamingPlayer {
  constructor() {
    this.audioContext = new (window.AudioContext || window.webkitAudioContext)();
    this.sampleRate = null;
    this.numChannels = null;
    this.bitsPerSample = 16;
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
    // plays at the voice's natural rate — no pitch/speed distortion.
    this.audioSecondsScheduled = 0;
  }

  setFormat(sampleRate, channels, bitsPerSample) {
    this.sampleRate = sampleRate;
    this.numChannels = channels;
    this.bitsPerSample = bitsPerSample || 16;
  }

  pushPcm(chunk) {
    if (this.stopped || !this.sampleRate) return;
    this._appendPcm(chunk);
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
    try {
      this.audioContext.close();
    } catch {}
  }

  _appendPcm(chunk) {
    const merged = new Uint8Array(this.pcmData.length + chunk.length);
    merged.set(this.pcmData, 0);
    merged.set(chunk, this.pcmData.length);
    this.pcmData = merged;
  }

  _tryPlay(force) {
    if (!this.sampleRate || this.stopped) return;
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
// PCM -> WAV Blob (headers were stripped per-sentence on the wire)
// ============================================================

function concatUint8(arrays) {
  let total = 0;
  for (const a of arrays) total += a.length;
  const result = new Uint8Array(total);
  let offset = 0;
  for (const a of arrays) {
    result.set(a, offset);
    offset += a.length;
  }
  return result;
}

function pcmToWavBlob(pcmBytes, sampleRate, channels, bitsPerSample) {
  const bytesPerSample = bitsPerSample / 8;
  const blockAlign = channels * bytesPerSample;
  const byteRate = sampleRate * blockAlign;
  const dataSize = pcmBytes.length;
  const buffer = new ArrayBuffer(44 + dataSize);
  const view = new DataView(buffer);

  function writeString(offset, str) {
    for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i));
  }

  writeString(0, "RIFF");
  view.setUint32(4, 36 + dataSize, true);
  writeString(8, "WAVE");
  writeString(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, channels, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, byteRate, true);
  view.setUint16(32, blockAlign, true);
  view.setUint16(34, bitsPerSample, true);
  writeString(36, "data");
  view.setUint32(40, dataSize, true);
  new Uint8Array(buffer, 44).set(pcmBytes);

  return new Blob([buffer], { type: "audio/wav" });
}

// ============================================================
// Generation flow (WebSocket)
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
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    try {
      ws.close();
    } catch {}
  }
  ws = null;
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
  resetTimeline();
  terminalReached = false;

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

function wsUrl(path) {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${location.host}${path}`;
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

  const initMsg = { text };
  if (activeTab === "builtin" && voiceSelect.value) {
    initMsg.voice_url = voiceSelect.value;
  } else if (activeTab === "url" && voiceUrlInput.value.trim()) {
    initMsg.voice_url = voiceUrlInput.value.trim();
  } else if (activeTab === "upload" && voiceFileInput.files[0]) {
    try {
      initMsg.voice_wav_base64 = await fileToBase64(voiceFileInput.files[0]);
      initMsg.voice_wav_name = voiceFileInput.files[0].name;
    } catch {
      showError("Could not read the voice sample file.");
      setUiGenerating(false);
      return;
    }
  }

  player = new StreamingPlayer();
  const genStart = performance.now();
  let firstAudioTime = null;
  let format = null;
  const pcmChunks = [];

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

  function fail(message) {
    terminalReached = true;
    stopEstimateHighlight();
    if (player) player.stop();
    setStatus("Error", "error");
    showError(message || "Something went wrong.");
    setUiGenerating(false);
  }

  try {
    ws = new WebSocket(wsUrl("/api/tts/ws"));
  } catch {
    fail("Could not open a connection to the server.");
    return;
  }
  ws.binaryType = "arraybuffer";
  const thisWs = ws; // pin this exact connection for the guards below

  ws.onopen = () => {
    if (ws !== thisWs) return;
    thisWs.send(JSON.stringify(initMsg));
  };

  ws.onmessage = (event) => {
    if (ws !== thisWs) return; // stale connection superseded by a newer run
    if (typeof event.data === "string") {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }

      switch (msg.type) {
        case "format":
          format = msg;
          player.setFormat(msg.sampleRate, msg.channels, msg.bitsPerSample);
          break;

        case "sentence":
          addSentenceToTimeline(msg);
          break;

        case "audio_done": {
          player.finish();
          const totalTime = (performance.now() - genStart) / 1000;
          if (format) {
            const pcmAll = concatUint8(pcmChunks);
            const blob = pcmToWavBlob(pcmAll, format.sampleRate, format.channels, format.bitsPerSample);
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
          }
          break;
        }

        case "alignment":
          alignmentWords = msg.words && msg.words.length ? msg.words : null;
          alignmentPointer = 0;
          break;

        case "alignment_error":
          // Silent degrade — sentence-duration pacing keeps working.
          console.warn("Forced alignment unavailable:", msg.message);
          break;

        case "error":
          fail(msg.message);
          break;

        case "done":
          break;
      }
    } else {
      const chunk = new Uint8Array(event.data);
      pcmChunks.push(chunk);
      if (player) player.pushPcm(chunk);
    }
  };

  ws.onclose = () => {
    if (ws !== thisWs) return; // this connection was already superseded
    if (generating && !terminalReached) {
      // Connection dropped before we ever reached a terminal state
      // (playback finished or an explicit error was reported).
      fail("Connection closed unexpectedly.");
    }
  };
}

function cancelGeneration(reason) {
  terminalReached = true;
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    try {
      ws.close();
    } catch {}
  }
  if (player) player.stop();
  stopEstimateHighlight();
  setUiGenerating(false);
  setStatus(reason, null);
}

function finishRun() {
  terminalReached = true;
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
    const idx = getWordIndexForElapsed(finalAudio.currentTime);
    if (idx !== null) highlightWord(Math.min(idx, wordSpans.length - 1));
  });

  seekSlider.addEventListener("input", () => {
    scrubbing = true;
    if (!finalAudio.duration) return;
    const frac = seekSlider.value / 1000;
    finalAudio.currentTime = frac * finalAudio.duration;
    timeDisplay.textContent = `${formatTime(finalAudio.currentTime)} / ${formatTime(finalAudio.duration)}`;
    const idx = getWordIndexForElapsed(finalAudio.currentTime);
    if (idx !== null) highlightWord(Math.min(idx, wordSpans.length - 1));
  });
  seekSlider.addEventListener("change", () => {
    scrubbing = false;
  });
}