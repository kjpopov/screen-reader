const key = "screen-reader.preferences.v1";

// Persist only these controls. Ignore stale or invalid values individually.
export function preferences(value) {
  const p = value ?? {};
  return {
    voice: typeof p.voice === "string" ? p.voice : "",
    font: ["mono", "sans", "serif"].includes(p.font) ? p.font : "mono",
    size: Number.isInteger(p.size) && p.size >= 16 && p.size <= 48 && p.size % 2 === 0 ? p.size : 26,
    spacing: [1.4, 1.75, 2.1].includes(p.spacing) ? p.spacing : 1.75,
    speed: Number.isFinite(p.speed) && p.speed >= 0.5 && p.speed <= 2 && Number.isInteger(p.speed * 20) ? p.speed : 1,
  };
}

export function loadPreferences() {
  try { return preferences(JSON.parse(localStorage.getItem(key))); }
  catch { return preferences(); }
}

export function savePreferences(settings) {
  try { localStorage.setItem(key, JSON.stringify(preferences(settings))); }
  catch { /* Private browsing and storage quotas must not prevent reading. */ }
}
