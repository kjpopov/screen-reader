// Map native UTF-8 byte boundaries to browser UTF-16 string positions once per document.
export class SourceText {
  constructor(text) {
    this.text = text;
    this.bytes = new Uint32Array(text.length + 1);
    let index = 0, byte = 0;
    for (const char of text) {
      const code = char.codePointAt(0);
      this.bytes[index++] = byte;
      if (char.length === 2) this.bytes[index++] = byte;
      byte += code < 128 ? 1 : code < 2048 ? 2 : code < 65536 ? 3 : 4;
    }
    this.bytes[index] = byte;
  }

  byteAt(index) { return this.bytes[index]; }

  indexAt(byte) {
    let low = 0, high = this.bytes.length;
    while (low < high) {
      const mid = Math.floor((low + high) / 2);
      if (this.bytes[mid] < byte) low = mid + 1;
      else high = mid;
    }
    if (low >= this.bytes.length || this.bytes[low] !== byte) throw new Error("Invalid word boundary.");
    return low;
  }
}

// The array index is the word's position in the current recording. Both players
// use seconds in the concatenated WAV, excluding network buffering time.
export class WordTimeline {
  starts = [];
  ends = [];
  duration = 0;

  appendChunk({sampleOffset, words}, sampleRate) {
    for (const word of words) {
      this.starts.push((sampleOffset + word.beginSample) / sampleRate);
      this.ends.push((sampleOffset + word.endSample) / sampleRate);
    }
  }

  append({wordStart, wordCount, duration, wordStarts}) {
    for (let i = 0; i < wordCount; i++) {
      // A long token can span chunks. Keep its first onset.
      this.starts[wordStart + i] ??= this.duration + (wordStarts?.[i] ?? duration * i / wordCount);
    }
    this.duration += duration;
  }

  align(words) {
    // MMS_FA omits some tokens (e.g. numbers). Keep estimates in gaps when
    // possible, interpolating if they would cross an aligned boundary.
    let previous = -1;
    let lower = 0;
    const fillGap = (until, upper) => {
      const count = until - previous - 1;
      if (!count || (this.starts[previous + 1] >= lower && this.starts[until - 1] < upper)) return;
      for (let i = 0; i < count; i++) {
        this.starts[previous + 1 + i] = lower + (upper - lower) * i / count;
      }
    };
    for (const {wordIndex, start, end} of words) {
      if (wordIndex <= previous || wordIndex >= this.starts.length || start < lower || end > this.duration) continue;
      fillGap(wordIndex, start);
      this.starts[wordIndex] = start;
      previous = wordIndex;
      lower = end;
    }
    fillGap(this.starts.length, this.duration);
  }

  positionAt(seconds) {
    let low = 0, high = this.starts.length;
    while (low < high) {
      const mid = Math.floor((low + high) / 2);
      if (this.starts[mid] <= seconds) low = mid + 1;
      else high = mid;
    }
    const index = low - 1;
    const finished = index >= 0 && seconds >= this.ends[index];
    return {active: finished ? -1 : index, read: finished ? low : Math.max(0, index)};
  }

  indexAt(seconds) {
    return this.positionAt(seconds).active;
  }
}
