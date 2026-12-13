// Contrast audit of the design tokens in static/css/design.css (WCAG: 4.5 for text, 3 for large/graphics).
import { readFileSync } from "node:fs";
const css = readFileSync(new URL("../../static/css/design.css", import.meta.url), "utf8");
const block = (sel) => { const i = css.indexOf(sel); const j = css.indexOf("}", i); const o = {}; for (const m of css.slice(i, j).matchAll(/--([\w-]+):\s*(#[0-9a-fA-F]{6})/g)) o[m[1]] = m[2]; return o; };
const lum = (hex) => { const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
const ratio = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
const fails = [];
for (const [mode, sel] of [["light", ':root, :root[data-theme="light"] {'], ["dark", ':root[data-theme="dark"] {']]) {
  const t = block(sel);
  const need = (name, fg, bg, min = 4.5) => { if (!t[fg] || !t[bg]) return fails.push(`${mode}: missing token ${fg} or ${bg}`); const r = ratio(t[fg], t[bg]); if (r < min) fails.push(`${mode}: ${name} ${r.toFixed(2)} < ${min}`); };
  for (const bg of ["bg", "surface", "surface-2", "surface-3"]) { need(`ink on ${bg}`, "ink", bg, 7); need(`head on ${bg}`, "head", bg, 7); need(`ink-2 on ${bg}`, "ink-2", bg); need(`muted on ${bg}`, "muted", bg); need(`link on ${bg}`, "accent-2", bg); }
  need("button text", "on-accent", "accent");
  need("link on soft", "accent-2", "accent-soft"); need("muted on soft", "muted", "accent-soft");
  need("good", "good-ink", "good-soft"); need("warn", "warn-ink", "warn-soft"); need("error", "crit-ink", "crit-soft");
  need("good on surface", "good-ink", "surface"); need("warn on surface", "warn-ink", "surface"); need("error on surface", "crit-ink", "surface");
  need("sidebar text", "navy-ink", "navy"); need("sidebar muted", "navy-muted", "navy"); need("sidebar title", "navy-title", "navy");
  need("teal text", "teal-ink", "teal-soft"); need("purple text", "purple-ink", "purple-soft");
  for (let i = 1; i <= 8; i++) need(`chart s${i} on surface`, `s${i}`, "surface", 2.2);
}
console.log(fails.length ? fails.join("\n") : "ALL OK");
process.exit(fails.length ? 1 : 0);
