// Light / dark mode. The palette itself lives in css/design.css as tokens keyed on <html data-theme="light|dark">.
// The only thing saved is the mode: "light", "dark" or "system" (follow the device).
export const DEFAULT_PREFS = { mode: "system" };
const LS_KEY = "sms-appearance";
let current = { ...DEFAULT_PREFS };
let mq = null;

export const systemDark = () => { try { return matchMedia("(prefers-color-scheme: dark)").matches; } catch { return false; } };
export const resolveMode = (mode) => (mode === "dark" || (mode === "system" && systemDark()) ? "dark" : "light");
export const normalize = (p) => ({ mode: ["light", "dark", "system"].includes(p?.mode) ? p.mode : "system" });
export const getPrefs = () => ({ ...current });
export const isDark = () => document.documentElement.getAttribute("data-theme") === "dark";

export function applyPrefs(p) {
  current = normalize(p);
  const mode = resolveMode(current.mode), root = document.documentElement;
  root.setAttribute("data-theme", mode);
  root.style.colorScheme = mode;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", mode === "dark" ? "#0A0F1C" : "#101828");
  if (!mq && typeof matchMedia === "function") {
    mq = matchMedia("(prefers-color-scheme: dark)");
    mq.addEventListener?.("change", () => { if (current.mode === "system") applyPrefs(current); });
  }
}
export function loadLocal() {
  try { const raw = localStorage.getItem(LS_KEY); if (raw) return normalize(JSON.parse(raw)); } catch { /* storage unavailable */ }
  return null;
}
export function saveLocal(p) { try { localStorage.setItem(LS_KEY, JSON.stringify(normalize(p))); } catch { /* ignore */ } }
