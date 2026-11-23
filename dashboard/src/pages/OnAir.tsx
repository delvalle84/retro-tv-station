import { useState } from "react";
import type { Entry } from "../api";
import { api } from "../api";
import { dayHm, dur, episodeLabel, hm, hms, hmsClock, KIND_LABEL } from "../format";
import { useStation, useTick } from "../station";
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
  ].filter(Boolean).join("  ·  ");

  return (
    <Panel num="01" title="Now Playing" className="now" aside={on.block ?? "—"}>
      <div className="now-layout">
        <div className="monitor" aria-hidden={on.media_id == null}>
          {on.media_id != null ? <Thumb mediaId={on.media_id} alt="" /> : <StandbyCard />}
          <svg className="reticle" viewBox="0 0 100 75" preserveAspectRatio="none" aria-hidden="true">
            <path d="M6 10h8M10 6v8M86 10h8M90 6v8M86 65h8M90 61v8" />
          </svg>
          <span className="monitor-tag mono">{on.locked ? "MANUAL" : "LIVE"}</span>
        </div>
        <div className="now-main">
          <div className="kind-row">
            <span className="kind">
              {KIND_LABEL[on.kind]}{on.series_title ? ` · ${on.series_title} ${episodeLabel(on)}` : ""}{on.year ? ` · ${on.year}` : ""}
            </span>
            <span className="window mono">{hm(on.start, tz)} → {hm(on.end, tz)}</span>
          </div>
          <h1 className="title">{on.title}</h1>
          {on.info && <p className="synopsis">{on.info}</p>}
          <div className="meter" role="progressbar" aria-label="Broadcast progress"
               aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)}>
            <div className="meter-fill" style={{ width: `calc(${pct.toFixed(2)}% - 4px)` }} />
          </div>
          <div className="readouts">
            <div className="readout"><span className="label">Elapsed</span><span className="value mono">{hms(elapsed)}</span></div>
            <div className="readout"><span className="label">Remaining</span><span className="value mono">{hms(on.duration - elapsed)}</span></div>
            <div className="readout"><span className="label">Slot length</span><span className="value mono">{hms(on.duration)}</span></div>
          </div>
        </div>
      </div>
      {on.reason && <p className="reason"><span className="label">Why this is on</span>{on.reason}</p>}
      <div className="tech mono">{tech}</div>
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
  const idx = nxt ? s.up_next.findIndex((e) => e.id === nxt.id) : -1;
  const rows = groupBreaks(idx >= 0 ? s.up_next.slice(idx + 1) : s.up_next).slice(0, 8);

  return (
    <Panel num="02" title="Up Next" className="next" aside={nxt ? <span className="mono">IN {hms(nxt.start - now)}</span> : null}>
      <div className="feature">
        <span className="label">Next program</span>
        <div className="feature-time mono">{nxt ? `${dayHm(nxt.start, tz)} · ${dur(nxt.duration)}` : "--:--"}</div>
        <div className="feature-title">{nxt ? nxt.title : "Nothing scheduled"}</div>
        {nxt?.series_title && <div className="dim mono small">{nxt.series_title} {episodeLabel(nxt)}</div>}
        {nxt?.info && <p className="synopsis clamp">{nxt.info}</p>}
      </div>
      <ol className="rundown">
        {rows.map((r) => (
          <li key={r.id} className={r.isBreak ? "break" : ""}>
            <span className="t">{hm(r.start, tz)}</span>
            <span className="name" title={r.label}>{r.locked && <span className="lock" title="Manual override">◆ </span>}{r.label}</span>
            <span className="meta">{r.meta}</span>
          </li>
        ))}
      </ol>
    </Panel>
  );
}

interface Row { id: number; start: number; label: string; meta: string; isBreak: boolean; locked: boolean }

export function groupBreaks(entries: Entry[]): Row[] {
  const rows: (Row & { end: number; count: number })[] = [];
  for (const e of entries) {
    const isBreak = !(e.kind === "program" || e.kind === "short");
    const prev = rows[rows.length - 1];
    if (isBreak && prev?.isBreak) {
      prev.end = e.end;
      prev.count += 1;
      prev.label = `Break · ${prev.count} items`;
      prev.meta = dur(prev.end - prev.start);
    } else {
      rows.push({
        id: e.id, start: e.start, end: e.end, count: 1, isBreak, locked: e.locked,
        label: isBreak ? "Break · 1 item" : e.title,
        meta: isBreak ? dur(e.duration) : `${e.kind === "short" ? "Short · " : ""}${dur(e.duration)}`,
      });
    }
  }
  return rows;
}

function StationStatus() {
  const { status, tz, act } = useStation();
  const s = status!;
  const e = s.engine;
  const c = s.library.counts;
  const covered = s.schedule.coverage_end;
  const cells: [string, string, string?][] = [
    ["Playout", e?.mode.replace("_", " ") ?? "—", e?.mode === "on_air" ? "ok" : e?.mode === "slate" ? "" : "warn"],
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
        <button type="button" onClick={() => act("Library scan", api.scan, (r) => r.summary)}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M11 4a7 7 0 1 0 0 14a7 7 0 1 0 0-14M16 16l5 5" /></svg>Rescan library
        </button>
        <button type="button" onClick={() => confirm("Rebuild every program after the one on air now? Manual overrides are kept.")
          && act("Schedule rebuild", api.regenerate, (r) => `${r.scheduled} entries`)}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16v15H4zM4 10h16M8 3v4M16 3v4" /></svg>Rebuild schedule
        </button>
        <button type="button" onClick={() => act("Player restart", api.restartPlayer)}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 12a8 8 0 1 1-2.3-5.7M20 4v5h-5" /></svg>Restart player
        </button>
      </div>
    </Panel>
  );
}

function TransmitterLog() {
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
