// Display phosphor: the accent color for whatever is live or selected, like the tube color of an old monitor.
// Saved per browser, so a phone and a laptop can each have their own.

export type Phosphor = "amber" | "green" | "white";
// Under /alt the default phosphor is the theme's orange rather than amber.
const altTheme = /^\/alt\/?$/.test(window.location.pathname);
export const PHOSPHORS: { value: Phosphor; label: string }[] = [
  { value: "amber", label: altTheme ? "Orange" : "Amber" }, { value: "green", label: "Green" }, { value: "white", label: "White" },
];

const KEY = "wrtv.phosphor";

export function getPhosphor(): Phosphor {
  try {
    const v = localStorage.getItem(KEY);
    if (v === "green" || v === "white") return v;
  } catch { /* storage blocked: use the default */ }
  return "amber";
}

export function applyPhosphor(p: Phosphor = getPhosphor()) {
  if (p === "amber") delete document.documentElement.dataset.phosphor;
  else document.documentElement.dataset.phosphor = p;
}

export function setPhosphor(p: Phosphor) {
  try { localStorage.setItem(KEY, p); } catch { /* still applies for this visit */ }
  applyPhosphor(p);
}
