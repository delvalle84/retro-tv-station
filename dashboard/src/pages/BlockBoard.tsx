// Block Board, served at /board: a light, print-like On Air screen (see board.css).
// Reading order is the point: what's on now is the hero, what's next comes second, today's blocks are a
// compact strip underneath, and the station's health and log come last (with a banner up top if something
// needs attention). During an ad break the hero shows the program coming back, not the commercial. BoardShell frames every section under /board with a light top bar;
// the other sections are the regular console pages, restyled light by theme-board.css.
import { Welcome } from "./Welcome";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { api, type Block, type Entry } from "../api";
import { dur, episodeLabel, hm, hms, hmsClock, KIND_LABEL, minToTime, pad, stationDate, stationMidnight } from "../format";
import { Cast, directedBy, story } from "./Credits";
import { BackToSchedule } from "./Manual";
import { StationStatus, subline, TransmitterLog } from "./OnAir";
import { getBoardMode, setBoardMode, type BoardMode } from "../boardMode";
import { useStation, useTick } from "../station";

/** Today's weekday in the blocks' numbering (Mon = 0). */
const weekday = (ts: number, tz: number) => (stationDate(ts, tz).getUTCDay() + 6) % 7;

/** Today's blocks as they actually air, in minutes from midnight (an overnight block ends past 1440).
 *  Blocks overlap: the station airs the highest-priority one (newest first on a tie), like
 *  active_block() in station/scheduling/blocks.py. So a weekend matinee cuts the daytime rotation
 *  short, and tonight's one-off special replaces the usual Sunday movies entirely. */
function daySegments(blocks: Block[], day: number, date: string) {
  const live = blocks.filter((b) => b.enabled && b.days.includes(day)
    && (!b.start_date || date >= b.start_date) && (!b.end_date || date <= b.end_date));
  const span = (b: Block) => [b.start_min, b.end_min > b.start_min ? b.end_min : b.end_min + 1440];
  const rank = [...live].sort((a, b) => b.priority - a.priority || b.id - a.id);
  const edges = [...new Set(live.flatMap(span))].sort((a, b) => a - b);
  const out: { block: Block; start: number; end: number }[] = [];
  for (let i = 0; i < edges.length - 1; i++) {
    const [a, z] = [edges[i], edges[i + 1]];
    const top = rank.find((b) => { const [s, e] = span(b); return s <= a && z <= e; });
    if (!top) continue;
    const last = out[out.length - 1];
    if (last && last.block.id === top.id && last.end === a) last.end = z;
    else out.push({ block: top, start: a, end: z });
  }
  return out;
}

/** "in 12 min", "in 1 h 05 min", or "now". */
function until(sec: number): string {
  const m = Math.max(0, Math.round(sec / 60));
  if (m === 0) return "now";
  return m < 60 ? `in ${m} min` : `in ${Math.floor(m / 60)} h ${pad(m % 60)} min`;
}

const showName = (e: Entry) => e.series_title ?? e.title;
/** The line under the title: year or episode, how long a film is, and who directed it. */
const facts = (e: Entry) => [subline(e), !e.series_title && e.kind === "program" && e.media_duration ? dur(e.media_duration) : "", directedBy(e)].filter(Boolean).join(" · ");

/** Whether the station is really on the air, as far as the board can tell. Orange "live" styling is only for
 *  "live"; the other states say plainly what's wrong instead of implying the schedule is airing. */
type Air = "live" | "lost" | "off" | "standby" | "night";   // night: signed off until morning, on purpose
function useAir(): Air {
  const { status, linkOk } = useStation();
  if (!status || !linkOk) return "lost";
  const e = status.engine;
  if (!e) return "off";
  if (e.mode === "slate") return "standby";
  if (e.mode === "off_air") return "night";
  if (e.mode !== "on_air") return "off";
  if (e.backend !== "simulate" && !e.player_alive) return "off";
  return "live";
}
/** The logo's two halves: the name without its trailing number, and the channel. */
function useBrand(): [string, string] {
  const { status } = useStation();
  return [(status?.station.name ?? "UHF 13").replace(/\s*\d+\s*$/, "") || "UHF", pad(status?.station.channel ?? 13)];
}
function Still({ mediaId, label, className = "" }: { mediaId: number | null; label: string; className?: string }) {
  const [brand, number] = useBrand();
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [mediaId]);
  if (mediaId == null || failed) {
    return (
      <div className={`bb-still bb-still--empty ${className}`} aria-hidden="true">
        <span className="bb-still__mark">{brand}<b>{number}</b></span>
        {label && <span className="bb-still__label">{label}</span>}
      </div>
    );
  }
  return <img className={`bb-still ${className}`} src={api.thumbUrl(mediaId)} alt="" loading="lazy" onError={() => setFailed(true)} />;
}

const LIVE_FRAME_MS = 20_000;

/** The on-air picture: a live frame from the player, refreshed every LIVE_FRAME_MS while a program
 *  plays. Each frame loads before it replaces the last, so nothing flickers. The poster still shows
 *  until the first frame arrives, during breaks (entryId null), and when the player can't provide one. */
function LiveStill({ entryId, mediaId, label }: { entryId: number | null; mediaId: number | null; label: string }) {
  const [frame, setFrame] = useState<{ entry: number; url: string } | null>(null);
  useEffect(() => {
    if (entryId == null) return;
    let stopped = false;
    let failures = 0;
    let timer = 0;
    const grab = () => {
      if (!document.hidden) {   // no grabs for a tab nobody is looking at
        const url = `/api/onair/frame?e=${entryId}&t=${Date.now()}`;
        const img = new Image();
        img.onload = () => { if (!stopped) { failures = 0; setFrame({ entry: entryId, url }); } };
        img.onerror = () => { failures += 1; };
        img.src = url;
      }
      timer = window.setTimeout(grab, failures >= 3 ? LIVE_FRAME_MS * 3 : LIVE_FRAME_MS);   // back off if it keeps failing
    };
    grab();
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [entryId]);
  if (entryId != null && frame?.entry === entryId) {
    return <img className="bb-still bb-hero__still bb-still--live" src={frame.url} alt="" />;
  }
  return <Still mediaId={mediaId} label={label} className="bb-hero__still" />;
}

export function BlockBoard() {
  const { status, tz } = useStation();
  const air = useAir();
  const tick = useTick(1000);
  // Without a link the clock stops at the last moment the station answered, so nothing counts down on a guess.
  const now = air === "lost" && status ? status.server_time : tick;
  const [blocks, setBlocks] = useState<Block[] | null>(null);
  const [recent, setRecent] = useState<Entry[]>([]);
  const [fullInfo, setFullInfo] = useState(false);   // phones show 3 lines of the synopsis until tapped
  const [showWhy, setShowWhy] = useState(false);     // phones keep "Why this is on" folded away until asked   // phones show 3 lines of the synopsis until tapped
  const name = status?.station.name ?? "UHF 13";
  const on = status?.on_air ?? null;
  const next = status?.next_program ?? null;
  const midnight = stationMidnight(now, tz);

  useEffect(() => { api.blocks().then(setBlocks).catch(() => setBlocks([])); }, []);
  // The last few hours of the schedule, to find where an ad break started.
  useEffect(() => {
    if (!status) return;
    api.guide(status.server_time - 3 * 3600, 4).then((g) => setRecent(g.entries)).catch(() => {});
  }, [on?.id, !!status]);

  // An ad break (commercials and station IDs) runs until the next program. Then the hero features the program
  // coming back, with the break's own countdown, and "Up next" moves on to the one after.
  const inBreak = !!on && !!next && (on.kind === "commercial" || on.kind === "bumper" || (on.kind === "slate" && air === "live"));
  // The break began when the last program before it ended (or with this entry, if that isn't loaded yet).
  const programEnds = recent.filter((e) => (e.kind === "program" || e.kind === "short") && e.end <= now).map((e) => e.end);
  const breakStart = inBreak ? (programEnds.length ? Math.max(...programEnds) : on!.start) : 0;
  const featured = inBreak ? next : on;
  const upNext = inBreak ? status?.later[0] ?? null : next;
  const later = (status?.later ?? []).slice(inBreak ? 1 : 0, inBreak ? 4 : 3);
  const span = inBreak ? { start: breakStart, end: next!.start } : on ? { start: on.start, end: on.end } : null;

  const today = useMemo(() => daySegments(blocks ?? [], weekday(now, tz), stationDate(now, tz).toISOString().slice(0, 10)),
    [blocks, Math.floor((now + tz) / 86400), tz]);

  const nowMin = (now - midnight) / 60;
  const length = span ? Math.max(0, span.end - span.start) : 0;
  const elapsed = span ? Math.min(length, Math.max(0, now - span.start)) : 0;
  const pct = length > 0 ? (elapsed / length) * 100 : 0;


  // A station with nothing to show yet has only the getting-started list.
  if (status?.welcome && !status.library.counts.program) return <div className="bb-body"><Welcome /></div>;
  return (
    <div className={`bb-body is-${air}`}>
        <Welcome />
        <HealthBanner />

        {/* 1. What's on now (or, during a break, the program coming back) */}
        <section className={`bb-hero ${inBreak ? "is-break" : ""}`} aria-labelledby="bb-now-title">
          <div className="bb-hero__media">
            {/* The still as if on the set itself: scanlines, grain, a rolling hum bar, vignette and glass. */}
            <div className="bb-crt">
              <LiveStill entryId={air === "live" && !inBreak && on ? on.id : null}
                         mediaId={featured?.media_id ?? null} label={featured?.block ?? ""} />
              <span className="bb-crt__grain" aria-hidden="true" />
              <span className="bb-crt__fx" aria-hidden="true" />
              {/* Why it's on, as a station lower-third over the picture (in the letterbox bar for widescreen). */}
              {featured?.reason && (
                <>
                  <p className={`bb-chyron ${showWhy ? "is-open" : ""}`} onClick={() => setShowWhy(false)}>
                    <span className="bb-chyron__label">Why this is on</span>{featured.reason}
                  </p>
                  {!showWhy && (
                    <button type="button" className="bb-why" onClick={() => setShowWhy(true)}
                            aria-label="Why this is on">Why?</button>
                  )}
                </>
              )}
            </div>
          </div>
          <div className="bb-hero__copy">
            <div className="bb-eyebrow">
              <span className={`bb-live bb-live--${air}`}><span className="bb-dot" aria-hidden="true" />
                {air === "lost" ? "Signal lost"
                  : air === "off" ? (status?.engine?.mode === "recovering" ? "Recovering" : status?.engine?.mode === "starting" ? "Starting up" : "Off air")
                  : air === "standby" ? "Stand by"
                  : air === "night" ? "Signed off"
                  : inBreak ? "In a break" : on ? "On air now" : "Stand by"}
              </span>
              {inBreak && <span className="bb-label bb-label--ink">Back at {hm(next!.start, tz)}</span>}
              {featured?.block && <span className="bb-label">{featured.block}</span>}
              {!inBreak && on && <span className="bb-label bb-hero__window">{hm(on.start, tz)} → {hm(on.end, tz)}</span>}
            </div>
            {status && air === "lost" && (
              <p className="bb-airing">No contact with the station since {hm(status.server_time, tz)}. Last known schedule:</p>
            )}
            {air === "night" && on && <p className="bb-airing">The broadcast day is over. Back on the air at {hm(on.end, tz)}.</p>}
            {(air === "off" || air === "standby") && featured && (
              <p className="bb-airing">Nothing is airing right now. Scheduled:</p>
            )}
            {air === "live" && inBreak && (
              <p className="bb-airing">Now airing: {on!.kind === "slate" ? <b>What's coming up</b> : <><b>{on!.title}</b> · {KIND_LABEL[on!.kind]}</>}. Coming back:</p>
            )}
            <h1 className="bb-hero__title" id="bb-now-title">
              {featured ? showName(featured) : status ? "Off the air" : "Acquiring signal…"}
            </h1>
            {featured && facts(featured) && <p className="bb-hero__sub">{facts(featured)}</p>}
            {featured?.info && (
              <p className={`bb-hero__info ${fullInfo ? "is-open" : ""}`} onClick={() => setFullInfo((v) => !v)}>
                {story(featured).plot}
              </p>
            )}
            {span && (
              <div className="bb-progress">
                <div className="bb-progress__bar" role="progressbar"
                     aria-label={inBreak ? "Time through this break" : "Time through this program"}
                     aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)}>
                  <span style={{ width: `${pct}%` }} />
                </div>
                <dl className="bb-readouts">
                  <div><dt>{inBreak ? "Break so far" : "Elapsed"}</dt><dd>{hms(elapsed)}</dd></div>
                  <div className="is-key"><dt>{inBreak ? "Back in" : "Remaining"}</dt><dd>{hms(length - elapsed)}</dd></div>
                  <div><dt>{inBreak ? "Break length" : "Slot length"}</dt><dd>{hms(length)}</dd></div>
                </dl>
              </div>
            )}
            {air === "live" && on && !inBreak && <BackToSchedule entry={on} className="bb-manual" />}
            {featured && <Cast entry={featured} />}
            {!on && status && <p className="bb-hero__info">Nothing is scheduled right now. Check the Guide or rebuild the schedule in Settings.</p>}
          </div>
        </section>

        {/* 2. What's next, then the rest of the evening */}
        <section className="bb-next" aria-labelledby="bb-next-title">
          <h2 className="bb-label bb-label--lg bb-next__head" id="bb-next-title">Coming up</h2>
          {upNext ? (
            <article className="bb-next__main">
              <Still mediaId={upNext.media_id} label="" className="bb-next__still" />
              <div className="bb-next__copy">
                <div className="bb-eyebrow">
                  <span className="bb-label bb-label--ink">{inBreak ? "After that" : "Up next"}</span>
                  <span className="bb-label">{hm(upNext.start, tz)} · {until(upNext.start - now)}</span>
                </div>
                <h2 className="bb-next__title">{showName(upNext)}</h2>
                {subline(upNext) && <p className="bb-next__sub">{subline(upNext)}</p>}
                {upNext.info && <p className="bb-next__info">{story(upNext).plot}</p>}
              </div>
            </article>
          ) : (
            <p className="bb-empty">Nothing else is scheduled yet.</p>
          )}
          {later.length > 0 && (
            <ol className="bb-later" aria-label="Later">
              {later.map((e) => (
                <li key={e.id}>
                  <time>{hm(e.start, tz)}</time>
                  <span className="bb-later__title">{showName(e)}{episodeLabel(e) && <small> {episodeLabel(e)}</small>}</span>
                  {e.block && e.block !== on?.block && <span className="bb-later__block">{e.block}</span>}
                </li>
              ))}
              <li className="bb-later__more"><a href="#/guide">Full guide →</a></li>
            </ol>
          )}
        </section>

        {/* 3. Today's blocks, for context */}
        {today.length > 0 && (
          <section className="bb-day" aria-labelledby="bb-day-title">
            <h2 className="bb-label bb-label--lg" id="bb-day-title">Today on {name}</h2>
            <ol className="bb-strip">
              {today.map(({ block: b, start, end }) => {
                const live = nowMin >= start && nowMin < end;
                const past = nowMin >= end;
                const fill = live ? ((nowMin - start) / (end - start)) * 100 : past ? 100 : 0;
                return (
                  <li key={`${b.id}-${start}`} className={`bb-seg ${live ? "is-live" : ""} ${past ? "is-past" : ""}`} title={b.notes || undefined}>
                    <span className="bb-seg__bar" aria-hidden="true"><span style={{ width: `${fill}%` }} /></span>
                    <span className="bb-seg__time">{minToTime(start)}–{minToTime(end)}</span>
                    <span className="bb-seg__name">{b.name}{live && <span className="bb-sr"> (on now)</span>}</span>
                  </li>
                );
              })}
            </ol>
          </section>
        )}

        {/* 4. The station itself: health, controls and the transmitter log */}
        {status && (
          <section className="bb-station" id="bb-station" aria-label="Station">
            <StationStatus />
            <TransmitterLog />
          </section>
        )}
    </div>
  );
}

/** Shown only when something needs attention: no link, playout not running, player down, schedule running
 *  out, or a recent fault. Offers the fix where there is one, and a jump to the station details. */
function HealthBanner() {
  const { status, linkOk, tz, act } = useStation();
  if (!status) return null;
  const e = status.engine;
  const issues: { text: string; fix?: { label: string; run: () => void } }[] = [];
  if (!linkOk) issues.push({ text: "Lost contact with the station. Showing the last known state." });
  if (e && !["on_air", "slate", "off_air"].includes(e.mode)) issues.push({ text: `Playout is ${e.mode.replace("_", " ")}.` });
  if (e && e.backend !== "simulate" && !e.player_alive) {
    issues.push({ text: "The player is down.", fix: { label: "Restart player", run: () => act("Player restart", api.restartPlayer) } });
  }
  const covered = status.schedule.coverage_end;
  if (!covered || covered - status.server_time < 6 * 3600) {
    issues.push({
      text: covered ? `The schedule runs out at ${hm(covered, tz)}.` : "Nothing is scheduled.",
      fix: { label: "Rebuild schedule", run: () => act("Schedule rebuild", api.regenerate, (r) => `${r.scheduled} entries`) },
    });
  }
  if (e?.last_error && status.server_time - e.last_error.ts < 3600) {
    issues.push({ text: `Fault at ${hm(e.last_error.ts, tz)}: ${e.last_error.msg}` });
  }
  if (issues.length === 0) return null;
  return (
    <div className="bb-alert" role="alert">
      <span className="bb-alert__icon" aria-hidden="true">!</span>
      <ul>
        {issues.map((i) => (
          <li key={i.text}>
            <span>{i.text}</span>
            {i.fix && <button type="button" className="small" onClick={i.fix.run}>{i.fix.label}</button>}
          </li>
        ))}
      </ul>
      <button type="button" className="ghost small"
              onClick={() => document.getElementById("bb-station")?.scrollIntoView({ behavior: "smooth" })}>
        Station details ↓
      </button>
    </div>
  );
}

const MODES: { value: BoardMode; label: string; icon: string }[] = [
  { value: "auto", label: "Match device", icon: "M4 5h16v11H4zM9 20h6M12 16v4" },
  { value: "light", label: "Light", icon: "M12 4V2M12 22v-2M4 12H2M22 12h-2M5.6 5.6 4.2 4.2M19.8 19.8l-1.4-1.4M5.6 18.4l-1.4 1.4M19.8 4.2l-1.4 1.4M12 8a4 4 0 1 0 0 8a4 4 0 1 0 0-8" },
  { value: "dark", label: "Dark", icon: "M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z" },
];

/** Auto / Light / Dark for the board look. */
function ModeSwitch() {
  const [mode, setMode] = useState<BoardMode>(getBoardMode);
  const pick = (m: BoardMode) => { setMode(m); setBoardMode(m); };
  const i = MODES.findIndex((m) => m.value === mode);
  const nextMode = MODES[(i + 1) % MODES.length];
  return (
    <>
      <div className="bb-mode" role="group" aria-label="Appearance">
        {MODES.map((m) => (
          <button key={m.value} type="button" aria-pressed={mode === m.value} aria-label={m.label} title={m.label}
                  onClick={() => pick(m.value)}>
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d={m.icon} /></svg>
          </button>
        ))}
      </div>
      {/* Phones: one button showing the current look; each tap moves to the next. */}
      <button type="button" className="bb-mode-cycle" onClick={() => pick(nextMode.value)}
              aria-label={`Appearance: ${MODES[i].label}. Switch to ${nextMode.label}`} title={MODES[i].label}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d={MODES[i].icon} /></svg>
      </button>
    </>
  );
}

/** The /board frame: logo, a pill for every section, the appearance switch and the station clock.
 *  Identical on every section, so the header never shifts as you move around. */
export function BoardShell({ route, routes, icons, children }: {
  route: string; routes: readonly { id: string; label: string }[]; icons: Record<string, string>; children: ReactNode;
}) {
  const { status, linkOk, tz } = useStation();
  const air = useAir();
  const now = useTick(1000);
  const name = status?.station.name ?? "UHF 13";
  const [brand, number] = useBrand();
  const on = status?.on_air ?? null;
  const label = routes.find((r) => r.id === route)?.label ?? "";

  useEffect(() => {
    document.title = route === "onair" && on ? `${showName(on)} · ${name}` : `${label} · ${name}`;
  }, [route, on?.id, name, label]);

  return (
    <div className="board">
      <header className="bb-top">
        <a className="bb-logo" href="#/onair" aria-label={`${name}, On Air`}>
          <span>{brand}</span><b>{number}</b>
        </a>
        <nav className="bb-nav" aria-label="Sections">
          {routes.map((r) => (
            <a key={r.id} href={`#/${r.id}`} className={`bb-pill bb-pill--${r.id} ${r.id === route ? "bb-pill--on" : ""}`}
               aria-current={r.id === route ? "page" : undefined}>
              {/* On Air shows the live dot; the phone tab bar shows its TV icon with the dot as a badge. */}
              {r.id === "onair" && <span className={`bb-dot ${air === "live" ? "" : "is-off"}`} aria-hidden="true" />}
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d={icons[r.id]} /></svg>
              <span className="bb-pill__label">{r.label}</span>
              {r.id === "settings" && status?.update && <span className="update-dot" role="img" aria-label="Update available" />}
            </a>
          ))}
        </nav>
        <ModeSwitch />
        {/* Phones: Settings leaves the tab bar (five tabs at most) for a gear beside the appearance button. */}
        <a href="#/settings" className={`bb-settings-btn ${route === "settings" ? "is-on" : ""}`}
           aria-label={status?.update ? "Settings, update available" : "Settings"} aria-current={route === "settings" ? "page" : undefined}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d={icons.settings} /></svg>
          {status?.update && <span className="update-dot" aria-hidden="true" />}
        </a>
        <div className="bb-time">
          <span className="bb-label">{linkOk ? "Station time" : "No link to the station"}</span>
          <time className="bb-time__clock">{status ? hmsClock(now, tz).slice(0, 5) : "--:--"}</time>
        </div>
      </header>
      <main className={`bb-main bb-main--${route}`}>{children}</main>
    </div>
  );
}
