// Light or dark for the /board look. "auto" follows the device's setting. Saved per browser.

export type BoardMode = "auto" | "light" | "dark";
const KEY = "uhf13.board.mode";
const dark = () => window.matchMedia?.("(prefers-color-scheme: dark)");

export function getBoardMode(): BoardMode {
  try {
    const v = localStorage.getItem(KEY);
    if (v === "light" || v === "dark") return v;
  } catch { /* storage blocked: follow the device */ }
  return "auto";
}

export function applyBoardMode(mode: BoardMode = getBoardMode()) {
  const resolved = mode === "auto" ? (dark()?.matches ? "dark" : "light") : mode;
  document.documentElement.dataset.boardMode = resolved;
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", resolved === "dark" ? "#0b0b0c" : "#e9e7e2");
}

export function setBoardMode(mode: BoardMode) {
  try { localStorage.setItem(KEY, mode); } catch { /* still applies for this visit */ }
  applyBoardMode(mode);
}

/** Keep "auto" in step when the device switches between light and dark. */
export function watchBoardMode() {
  dark()?.addEventListener?.("change", () => { if (getBoardMode() === "auto") applyBoardMode("auto"); });
}
