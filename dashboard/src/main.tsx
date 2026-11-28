import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { StationProvider } from "./station";
import { applyPhosphor } from "./phosphor";
import "./styles.css";
import "./theme-alt.css";

// /alt serves the same dashboard in the alternate (portfolio) theme.
if (/^\/alt\/?$/.test(window.location.pathname)) document.documentElement.dataset.theme = "alt";
applyPhosphor();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <StationProvider>
      <App />
    </StationProvider>
  </StrictMode>,
);
