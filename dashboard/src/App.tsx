import { useEffect, useState } from "react";
import { hmsClock, longDate, pad, tzLabel } from "./format";
import { useStation, useTick } from "./station";
import { OnAir } from "./pages/OnAir";
import { GuidePage } from "./pages/Guide";
import { LibraryPage } from "./pages/Library";
import { BlocksPage } from "./pages/Blocks";
import { SettingsPage } from "./pages/Settings";
import { DirectorPage } from "./pages/Director";
import { BlockBoard, BoardShell } from "./pages/BlockBoard";

// Simple line icons, drawn on a 24x24 grid and stroked with the tab's text color.
const ICONS: Record<string, string> = {
  onair: "M3 8h18v12H3zM8 3l4 5 4-5M7 12h6M7 16h4M17 13v.01M17 16v.01",
  guide: "M4 4h16v16H4zM4 9h16M9 9v11M8 13h0M12 13h5M12 16h5",
  library: "M4 6h6l2 2h8v11H4zM4 10h16",
  blocks: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z",
  director: "M12 3v3M5 8h14v11H5zM9 13h.01M15 13h.01M9 16h6M3 12v3M21 12v3",
  settings: "M4 6h9M17 6h3M15 4v4M4 12h3M11 12h9M9 10v4M4 18h11M19 18h1M17 16v4",   // sliders; a sun-like gear read as Light mode
};

const ROUTES = [
  { id: "onair", label: "On Air", page: OnAir },
  { id: "guide", label: "Guide", page: GuidePage },
  { id: "library", label: "Library", page: LibraryPage },
  { id: "blocks", label: "Blocks", page: BlocksPage },
  { id: "director", label: "Director", page: DirectorPage },
  { id: "settings", label: "Settings", page: SettingsPage },
] as const;

type RouteId = (typeof ROUTES)[number]["id"];

function useHashRoute(): RouteId {
  const read = (): RouteId => {
    const id = window.location.hash.replace(/^#\/?/, "").split("?")[0];
    return (ROUTES.find((r) => r.id === id)?.id ?? "onair") as RouteId;
  };
  const [route, setRoute] = useState<RouteId>(read);
  useEffect(() => {
    const on = () => setRoute(read());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return route;
}

const MODE_LABEL: Record<string, [string, string]> = {
  on_air: ["ON AIR", "Broadcasting"], slate: ["STAND BY", "Slate on air"],
  off_air: ["SIGNED OFF", "Off the air until morning"],
  starting: ["STARTING", "Playout engine"], recovering: ["RECOVERING", "Restarting player"],
  offline: ["OFFLINE", "Player unavailable"], nolink: ["NO LINK", "Station unreachable"],
};

function Masthead({ route }: { route: RouteId }) {
  const { status, linkOk, tz } = useStation();
  const now = useTick(250);
  const mode = !linkOk ? "nolink" : status?.engine?.mode ?? "offline";
  const [label, sub] = MODE_LABEL[mode] ?? [mode.toUpperCase(), ""];

  useEffect(() => {
    if (status) document.title = `${status.station.name} · Station Control`;
  }, [status?.station.name]);

  return (
    <header className="masthead">
      <div className="ident">
        <div className="logo">
          <span className="stripes" aria-hidden="true"><i /><i /><i /></span>
          <div>
            <div className="callsign">{status?.station.name ?? "—"}</div>
            <span className="tagline">{status?.station.tagline}</span>
          </div>
        </div>
      </div>
      <nav className="tabs" aria-label="Sections">
        {ROUTES.map((r) => (
          <a key={r.id} href={`#/${r.id}`} className={r.id === route ? "on" : ""}
             aria-current={r.id === route ? "page" : undefined}>
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d={ICONS[r.id]} /></svg>{r.label}
            {r.id === "settings" && status?.update && <span className="update-dot" role="img" aria-label="Update available" />}
          </a>
        ))}
      </nav>
      <div className="lamp-module" data-mode={mode} title={sub}>
        <span className="lamp" aria-hidden="true" />
        <span className="lamp-label">{label}</span>
        <span className="lamp-channel">CH <b>{pad(status?.station.channel ?? 0)}</b></span>
      </div>
      <div className="clock-module">
        <div className="clock">{status ? hmsClock(now, tz) : "--:--:--"}</div>
        <div className="clock-meta">{status ? `${longDate(now, tz)} · ${tzLabel(tz)}` : "Connecting…"}</div>
      </div>
    </header>
  );
}

export function App() {
  const route = useHashRoute();
  const Page = ROUTES.find((r) => r.id === route)!.page;
  // Under /board every section sits in the light Block Board frame, and On Air is the board itself.
  if (document.documentElement.dataset.theme === "board") {
    return (
      <BoardShell route={route} routes={ROUTES} icons={ICONS}>
        {route === "onair" ? <BlockBoard /> : <Page />}
      </BoardShell>
    );
  }
  return (
    <div className="console">
      <Masthead route={route} />
      <main><Page /></main>
    </div>
  );
}
