import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { StationProvider } from "./station";
import { applyPhosphor } from "./phosphor";
import "./styles.css";
import "./theme-alt.css";

// /alt serves the same dashboard in the alternate (portfolio) theme; /board swaps On Air for the Block Board.
const variant = window.location.pathname.match(/^\/(alt|board)\/?$/)?.[1];
if (variant) document.documentElement.dataset.theme = variant;
applyPhosphor();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <StationProvider>
      <App />
    </StationProvider>
  </StrictMode>,
);
