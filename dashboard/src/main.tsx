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

// /alt serves the same dashboard in the alternate (portfolio) theme; /board swaps On Air for the Block Board.
const variant = window.location.pathname.match(/^\/(alt|board)\/?$/)?.[1];
if (variant) document.documentElement.dataset.theme = variant;
if (document.documentElement.dataset.theme === "board") { applyBoardMode(); watchBoardMode(); }
applyPhosphor();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <StationProvider>
      <App />
    </StationProvider>
  </StrictMode>,
);
