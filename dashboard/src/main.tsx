import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { StationProvider } from "./station";
import { applyPhosphor } from "./phosphor";
import { applyBoardMode, watchBoardMode } from "./boardMode";
import "./styles.css";
import "./theme-alt.css";
// The /board styles load last: their overrides tie with styles.css on specificity and win by order.
import "./board.css";
import "./theme-board.css";

// Which look to show, from the address: the Block Board is the main design (/, and /board for old links),
// /classic is the original Station Control console, /alt is the console in the portfolio theme.
// A host page can set data-theme itself first (the design preview does), and that wins.
const root = document.documentElement;
if (!root.dataset.theme) {
  const path = window.location.pathname.replace(/\/+$/, "") || "/";
  root.dataset.theme = path === "/alt" ? "alt" : path === "/classic" ? "classic" : "board";
}
if (document.documentElement.dataset.theme === "board") { applyBoardMode(); watchBoardMode(); }
applyPhosphor();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <StationProvider>
      <App />
    </StationProvider>
  </StrictMode>,
);
