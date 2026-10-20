// Reads a theme token from tokens.css so canvas-drawn UI (Chart.js) stays in sync
// with the CSS theme instead of duplicating hex values.
export function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}
