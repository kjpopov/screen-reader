// The array index is the word's position in the original text. Both players
// use seconds in the concatenated WAV, excluding network buffering time.
export class WordTimeline {
  starts = [];
  duration = 0;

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

  indexAt(seconds) {
    let low = 0, high = this.starts.length;
    while (low < high) {
      const mid = Math.floor((low + high) / 2);
      if (this.starts[mid] <= seconds) low = mid + 1;
      else high = mid;
    }
    return low - 1;
  }
}
