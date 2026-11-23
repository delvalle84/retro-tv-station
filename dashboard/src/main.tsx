import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { StationProvider } from "./station";
import { applyPhosphor } from "./phosphor";
import "./styles.css";

applyPhosphor();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <StationProvider>
      <App />
    </StationProvider>
  </StrictMode>,
);
