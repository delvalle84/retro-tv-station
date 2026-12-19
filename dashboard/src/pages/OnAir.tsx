import { useState } from "react";
import { Cast, directedBy, story } from "./Credits";
import { BackToSchedule } from "./Manual";
import type { Entry } from "../api";
import { api } from "../api";
import { dayHm, dayName, dur, episodeLabel, hm, hms, hmsClock, KIND_LABEL, stationDate } from "../format";
import { useStation, useTick } from "../station";
import { scanWords } from "./Settings";
import { Panel, Thumb } from "../ui";

export function OnAir() {
  const { status } = useStation();
  if (!status) return <div className="loading">Acquiring signal…</div>;
  return (
    <div className="grid onair-grid">
      <NowPlaying />
      <UpNext />
      <StationStatus />
      <TransmitterLog />
    </div>
  );
}

function NowPlaying() {
  const { status, tz } = useStation();
  const now = useTick(500);
  const on = status!.on_air;
  if (!on) {
    return (
      <Panel num="01" title="Now Playing" className="now">
        <h1 className="title">Off the air</h1>
        <p className="dim">Nothing is scheduled. Rescan the library or rebuild the schedule in Settings.</p>
      </Panel>
    );
  }
  const elapsed = Math.min(on.duration, Math.max(0, now - on.start));
  const pct = on.duration > 0 ? (elapsed / on.duration) * 100 : 0;
  const tech = [
    on.width && on.height ? `${on.width}×${on.height}` : null, on.video_codec, on.audio_codec,
    `Entry #${on.id}`, on.media_id ? `Media #${on.media_id}` : null,
  ].filter(Boolean) as string[];

  return (
    <Panel num="01" title="Now Playing" className="now" aside={on.block ?? "—"}>
      <div className="now-layout">
        <div className="monitor-col">
          <div className="monitor" aria-hidden={on.media_id == null}>
            {on.media_id != null ? <Thumb mediaId={on.media_id} alt="" /> : <StandbyCard />}
            <svg className="reticle" viewBox="0 0 100 75" preserveAspectRatio="none" aria-hidden="true">
              <path d="M6 10h8M10 6v8M86 10h8M90 6v8M86 65h8M90 61v8" />
            </svg>
            <span className="monitor-tag mono">{on.locked ? "MANUAL" : "LIVE"}</span>
          </div>
          <div className="tech mono">{tech.map((t) => <span key={t}>{t}</span>)}</div>
        </div>
        <div className="now-main">
          <div className="kind-row">
            <span className="kind">{KIND_LABEL[on.kind]}{!on.series_title && on.year ? ` · ${on.year}` : ""}</span>
            <span className="window mono">{hm(on.start, tz)} → {hm(on.end, tz)}</span>
          </div>
          <h1 className={on.series_title ? "title has-episode" : "title"}>{on.series_title ?? on.title}</h1>
          {on.series_title && <div className="episode mono">{subline(on)}</div>}
          {directedBy(on) && <div className="episode mono">{directedBy(on)}</div>}
          {on.info && <p className="synopsis">{story(on).plot}</p>}
          <Cast entry={on} />
          <div className="meter" role="progressbar" aria-label="Broadcast progress"
               aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)}>
            <div className="meter-fill" style={{ width: `calc(${pct.toFixed(2)}% - 4px)` }} />
          </div>
          <div className="readouts">
            <div className="readout"><span className="label">Elapsed</span><span className="value mono">{hms(elapsed)}</span></div>
            <div className="readout"><span className="label">Remaining</span><span className="value mono">{hms(on.duration - elapsed)}</span></div>
            <div className="readout"><span className="label">Slot length</span><span className="value mono">{hms(on.duration)}</span></div>
          </div>
          <BackToSchedule entry={on} className="manual-row" />
          {on.reason && <p className="reason"><span className="label">Why this is on</span>{on.reason}</p>}
        </div>
      </div>
    </Panel>
  );
}

/** The station's test card (if one is configured), else a text slate. Matches what the TV shows. */
function StandbyCard() {
  const [failed, setFailed] = useState(false);
  if (failed) return <div className="monitor-slate">PLEASE<br />STAND BY</div>;
  return <img className="standby-card" src="/api/standby" alt="Please stand by test card" onError={() => setFailed(true)} />;
}

function UpNext() {
  const { status, tz } = useStation();
  const now = useTick(1000);
  const s = status!;
  const nxt = s.next_program;
  const day = (ts: number) => stationDate(ts, tz).getUTCDate();

  return (
    <Panel num="02" title="Up Next" className="next" aside={nxt ? <span className="mono">IN {hms(nxt.start - now)}</span> : null}>
      <div className="feature">
        <span className="label">Next program</span>
        <div className="feature-time mono">{nxt ? `${dayHm(nxt.start, tz)} · ${dur(nxt.duration)}` : "--:--"}</div>
        <div className="feature-title">{nxt ? nxt.series_title ?? nxt.title : "Nothing scheduled"}</div>
        {nxt && subline(nxt) && <div className="dim mono small">{subline(nxt)}</div>}
        {nxt?.info && <p className="synopsis clamp">{story(nxt).plot}</p>}
      </div>
      {s.later.length > 0 && <div className="label later-head">Later on {s.station.name}</div>}
      <ol className="rundown">
        {s.later.map((e, i) => {
          const prevStart = i === 0 ? nxt?.start : s.later[i - 1].start;
          const newDay = prevStart != null && day(e.start) !== day(prevStart);
          return (
            <li key={e.id} className={newDay ? "new-day" : ""} data-day={newDay ? dayName(e.start, tz) : undefined}>
              <span className="t">{hm(e.start, tz)}</span>
              <span className="name" title={e.title}>
                {e.locked && <span className="lock" title="Manual override">◆ </span>}{e.series_title ?? e.title}
                <span className="sub">{subline(e)}</span>
              </span>
              <span className="meta">{dur(e.duration)}</span>
            </li>
          );
        })}
      </ol>
      <a className="guide-link" href="#/guide">Full guide →</a>
    </Panel>
  );
}

/** The small line under a guide title: episode number and title for TV, year for films. */
export function subline(e: Entry): string {
  if (!e.series_title) return e.year ? String(e.year) : "";
  return [episodeLabel(e), episodeTitle(e.title, e.series_title)].filter(Boolean).join(" · ");
}

/** The program notes without a leading "Episode Title: " that repeats the heading just above them. */
export function synopsis(e: Entry): string {
  const info = (e.info ?? "").trim();
  const colon = info.indexOf(":");
  if (colon <= 0 || colon > 120) return info;
  const norm = (s: string) => s.toLowerCase().replace(/["'“”‘’]/g, "").replace(/\s+/g, " ").trim();
  const lead = norm(info.slice(0, colon));
  const names = [e.title, e.series_title, e.series_title ? episodeTitle(e.title, e.series_title) : null]
    .filter((n): n is string => !!n).map(norm);
  if (!names.includes(lead)) return info;
  const rest = info.slice(colon + 1).trim();
  return rest.charAt(0).toUpperCase() + rest.slice(1);
}

/** "The Munsters S01E04 Rock-A-Bye Munster" -> "Rock-A-Bye Munster": the title without the show name or episode code. */
function episodeTitle(title: string, series: string): string {
  let t = title.trim();
  if (t.toLowerCase().startsWith(series.toLowerCase())) t = t.slice(series.length);
  t = t.replace(/^[\s\-–—:·]*(S\d+\s*E\d+)?[\s\-–—:·]*/i, "");
  return t;
}

export function StationStatus() {
  const { status, tz, act } = useStation();
  const s = status!;
  const e = s.engine;
  const c = s.library.counts;
  const covered = s.schedule.coverage_end;
  const cells: [string, string, string?][] = [
    ["Playout", e?.mode.replace("_", " ") ?? "—", e?.mode === "on_air" ? "ok" : e?.mode === "slate" || e?.mode === "off_air" ? "" : "warn"],
    ["Output", e ? (e.backend === "simulate" ? "Simulated" : `${e.backend} · ${e.player_alive ? "alive" : "down"}`) : "—", e && !e.player_alive ? "warn" : ""],
    ["Scheduled through", covered ? dayHm(covered, tz) : "None", covered && covered - s.server_time < 6 * 3600 ? "warn" : ""],
    ["Uptime", e ? hms(e.uptime_s) : "—"],
    ["Library", `${c.program ?? 0} prg · ${(c.commercial ?? 0) + (c.bumper ?? 0) + (c.short ?? 0)} fill`],
    ["Offline media", String(s.library.unavailable), s.library.unavailable ? "warn" : ""],
    ["Player restarts", e ? String(e.player_restarts) : "—", e?.player_restarts ? "warn" : ""],
    ["Drift corrections", e ? String(e.drift_corrections) : "—"],
  ];
  const err = e?.last_error;
  return (
    <Panel num="03" title="Station Status" className="status">
      <dl className="cells">
        {cells.map(([k, v, cls]) => (
          <div className="cell" key={k}><dt>{k}</dt><dd className={cls} title={v}>{v}</dd></div>
        ))}
      </dl>
      {err && s.server_time - err.ts < 3600 && (
        <div className="fault">LAST FAULT {hm(err.ts, tz)} — {err.msg}</div>
      )}
      <div className="controls">
        <button type="button" onClick={() => act("Library scan", api.scan, (r) => scanWords(r).text)}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M11 4a7 7 0 1 0 0 14a7 7 0 1 0 0-14M16 16l5 5" /></svg>Rescan library
        </button>
        <button type="button" onClick={() => confirm("Rebuild every program after the one on air now? Manual overrides are kept.")
          && act("Schedule rebuilt", api.regenerate, (r) => `${r.scheduled.toLocaleString()} programs lined up`)}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16v15H4zM4 10h16M8 3v4M16 3v4" /></svg>Rebuild schedule
        </button>
        <button type="button" onClick={() => act("Player restarted. The picture comes back in a few seconds", api.restartPlayer)}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 12a8 8 0 1 1-2.3-5.7M20 4v5h-5" /></svg>Restart player
        </button>
      </div>
    </Panel>
  );
}

export function TransmitterLog() {
  const { status, tz } = useStation();
  const lines = status!.engine?.log ?? [];
  return (
    <Panel num="04" title="Transmitter Log" className="log">
      <ol className="log-lines mono">
        {lines.map((l, i) => (
          <li key={`${l.ts}-${i}`} className={l.level}>
            <span className="ts">{hmsClock(l.ts, tz)}</span>
            <span className="lvl">{l.level}</span>
            <span className="msg">{l.msg}</span>
          </li>
        ))}
      </ol>
    </Panel>
  );
}
