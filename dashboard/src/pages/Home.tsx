// Test homepage: a splash page styled after stephen-delvalle.com, in dark mode.
// Scoped under .home (see home.css) so it doesn't touch the Station Control theme.
import { useEffect } from "react";
import { dur, hm, hmsClock, pad, tzLabel } from "../format";
import { useStation, useTick } from "../station";
import "../home.css";

const SECTIONS = [
  { id: "onair", title: "On Air", sub: "LIVE / MONITOR", summary: "What's broadcasting right now, what's up next, and the transmitter log.", tags: "PLAYOUT · STATUS · LOG" },
  { id: "guide", title: "Guide", sub: "SCHEDULE / GRID", summary: "The program grid for the day and the days ahead, with manual overrides.", tags: "SCHEDULE · OVERRIDES" },
  { id: "library", title: "Library", sub: "MEDIA / CATALOG", summary: "Every program, short, commercial and bumper the station can play.", tags: "SERIES · COLLECTIONS · SCAN" },
  { id: "blocks", title: "Blocks", sub: "PROGRAMMING / RULES", summary: "Recurring time blocks and the filters that fill them.", tags: "DAYPARTS · FILTERS" },
  { id: "director", title: "Director", sub: "AI / ASSISTANT", summary: "Talk to the station's programming director and review what it changed.", tags: "CHAT · ACTIONS" },
  { id: "settings", title: "Settings", sub: "SYSTEM / PICTURE", summary: "Picture correction, phosphor color, library rescans and schedule rebuilds.", tags: "CRT · PICTURE · SYSTEM" },
];

// Contour lines for the hero background, echoing the portfolio's terrain motif.
function terrainPath(row: number, seed: number): string {
  const pts: string[] = [];
  const base = 40 + row * 22;
  for (let x = 0; x <= 100; x += 2) {
    const y = base
      - Math.sin((x + seed) / 9) * (6 + row * 1.2)
      - Math.sin((x * 1.7 + seed * 3) / 13) * 4
      - Math.exp(-(((x - 68) / 14) ** 2)) * (26 - row * 2.5);
    pts.push(`${x === 0 ? "M" : "L"}${x * 10} ${y.toFixed(1)}`);
  }
  return pts.join(" ");
}

function Terrain() {
  const rows = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9];
  return (
    <div className="h-terrain" aria-hidden="true">
      <svg viewBox="0 0 1000 300" preserveAspectRatio="none">
        {rows.map((r) => (
          <path key={r} d={terrainPath(r, r * 7)}
                className={r === 4 ? "hot" : r < 3 ? "far" : r < 7 ? "mid" : "near"} />
        ))}
      </svg>
    </div>
  );
}

function Player() {
  const { status, tz } = useStation();
  const now = useTick(500);
  const on = status?.on_air;
  const pct = on && on.duration > 0 ? Math.min(1, Math.max(0, (now - on.start) / on.duration)) : 0;
  return (
    <div className={`h-player ${on ? "is-playing" : ""}`}>
      <div className="h-player__head mono">
        <span>Now on CH {pad(status?.station.channel ?? 0)}</span>
        <a className="h-player__next" href="#/onair" aria-label="Open On Air" />
      </div>
      <div className="h-player__body">
        <div className="h-player__cover" aria-hidden="true">📺</div>
        <div className="h-player__meta">
          <div className="h-player__title">{on ? on.series_title ?? on.title : status ? "Off the air" : "Acquiring signal"}</div>
          <div className="h-player__sub mono">{on ? `${hm(on.start, tz)} – ${hm(on.end, tz)}` : "—"}</div>
        </div>
      </div>
      <div className="h-player__wave" aria-hidden="true">
        {Array.from({ length: 24 }, (_, i) => <span key={i} style={{ animationDelay: `${(i * 137) % 900}ms` }} />)}
      </div>
      <div className="h-player__progress"><span style={{ transform: `scaleX(${pct})` }} /></div>
      <div className="h-player__foot mono">
        <span>{on?.block ?? "UHF"}</span>
        <span>{on ? dur(on.duration) : "--:--"}</span>
      </div>
    </div>
  );
}

export function HomePage() {
  const { status, linkOk, tz } = useStation();
  const now = useTick(1000);
  const name = status?.station.name ?? "UHF 13";

  useEffect(() => { document.title = `${name} · Home`; }, [name]);

  return (
    <div className="home">
      <aside className="h-sidebar">
        <a className="h-brand" href="#/">
          <span className="h-brand__name">{name}</span>
          <span className="h-brand__role mono">{status?.station.tagline ?? "Retro TV Station"}</span>
        </a>
        <nav className="h-nav" aria-label="Sections">
          <a className="h-nav__link" href="#/" aria-current="page"><span className="h-nav__icon">●</span>Home</a>
          {SECTIONS.slice(0, 3).map((s) => (
            <a key={s.id} className="h-nav__link" href={`#/${s.id}`}><span className="h-nav__icon">→</span>{s.title}</a>
          ))}
        </nav>
        <div className="h-sidebar__bottom">
          <div className="h-dots" aria-hidden="true">
            {Array.from({ length: 33 }, (_, i) => <span key={i} style={{ animationDelay: `${(i % 11) * 120 + Math.floor(i / 11) * 60}ms` }} />)}
          </div>
          <Player />
        </div>
      </aside>

      <div className="h-main">
        <header className="h-topbar mono">
          <span className="h-topbar__disciplines">
            Broadcast <span className="h-sep">/</span> Playout <span className="h-sep">/</span> Scheduling
            <span className="h-topbar__ring" aria-hidden="true" />
          </span>
          <span className="h-topbar__end">
            <span className="h-topbar__coords">{linkOk ? "SIGNAL LOCKED" : "NO LINK"}</span>
            <time>{status ? `${hmsClock(now, tz)} ${tzLabel(tz)}` : "--:--:--"}</time>
            <span className="h-orb" aria-hidden="true" />
          </span>
        </header>

        <div className="h-content">
          <section className="h-hero">
            <Terrain />
            <div className="h-hero__copy">
              <p className="h-eyebrow mono"><span className="h-orb" aria-hidden="true" />Station control · Test homepage</p>
              <h1 className="h-hero__title">
                Television the way it <span className="h-accent">used to feel.</span>
              </h1>
            </div>
            <p className="h-hero__intro">
              {name} schedules and plays a full broadcast day on a Raspberry Pi and a CRT: programs,
              shorts, commercials and bumpers, cut together like a real UHF station.
            </p>
            <div className="h-hero__actions">
              <a className="h-btn h-btn--primary" href="#/onair">Enter station <span aria-hidden="true">↗</span></a>
              <a className="h-btn" href="#/guide">See the guide</a>
            </div>
          </section>

          <section className="h-work">
            <div className="h-work__head mono">
              <h2>Sections</h2><span className="h-work__rule" /><span>{pad(SECTIONS.length)}</span>
            </div>
            <div className="h-grid">
              {SECTIONS.map((s, i) => (
                <a key={s.id} className="h-card" href={`#/${s.id}`}>
                  <div className="h-card__thumb" aria-hidden="true"><span>{pad(i + 1)}</span></div>
                  <div className="h-card__index mono">{pad(i + 1)} <span className="h-card__arrow">↗</span></div>
                  <h3 className="h-card__title">{s.title}</h3>
                  <div className="h-card__subtitle mono">{s.sub}</div>
                  <p className="h-card__summary">{s.summary}</p>
                  <div className="h-card__tags mono">{s.tags}</div>
                </a>
              ))}
            </div>
          </section>
        </div>

        <footer className="h-footer mono">
          <span>© {new Date().getFullYear()} {name}</span>
          <span>Ch {pad(status?.station.channel ?? 13)} · On the air</span>
        </footer>
      </div>
    </div>
  );
}
