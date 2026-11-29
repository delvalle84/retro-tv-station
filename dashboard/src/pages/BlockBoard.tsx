// Block Board, served at /board: a light, print-like On Air screen (see board.css).
// Reading order is the point: what's on now is the hero, what's next comes second, and today's blocks are a
// compact strip underneath for context. BoardShell frames every section under /board with a light top bar;
// the other sections are the regular console pages, restyled light by theme-board.css.
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { api, type Block, type Entry } from "../api";
import { episodeLabel, hm, hms, hmsClock, KIND_LABEL, minToTime, pad, stationDate, stationMidnight } from "../format";
import { subline, synopsis } from "./OnAir";
import { getBoardMode, setBoardMode, type BoardMode } from "../boardMode";
import { useStation, useTick } from "../station";

/** Today's weekday in the blocks' numbering (Mon = 0). */
const weekday = (ts: number, tz: number) => (stationDate(ts, tz).getUTCDay() + 6) % 7;

/** "in 12 min", "in 1 h 05 min", or "now". */
function until(sec: number): string {
  const m = Math.max(0, Math.round(sec / 60));
  if (m === 0) return "now";
  return m < 60 ? `in ${m} min` : `in ${Math.floor(m / 60)} h ${pad(m % 60)} min`;
}

const showName = (e: Entry) => e.series_title ?? e.title;
function Still({ mediaId, label, className = "" }: { mediaId: number | null; label: string; className?: string }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [mediaId]);
  if (mediaId == null || failed) {
    return (
      <div className={`bb-still bb-still--empty ${className}`} aria-hidden="true">
        <span className="bb-still__mark">UHF<b>13</b></span>
        {label && <span className="bb-still__label">{label}</span>}
      </div>
    );
  }
  return <img className={`bb-still ${className}`} src={api.thumbUrl(mediaId)} alt="" loading="lazy" onError={() => setFailed(true)} />;
}

export function BlockBoard() {
  const { status, tz } = useStation();
  const now = useTick(1000);
  const [blocks, setBlocks] = useState<Block[] | null>(null);
  const name = status?.station.name ?? "UHF 13";
  const on = status?.on_air ?? null;
  const next = status?.next_program ?? null;
  const later = (status?.later ?? []).slice(0, 3);
  const midnight = stationMidnight(now, tz);

  useEffect(() => { api.blocks().then(setBlocks).catch(() => setBlocks([])); }, []);

  const today = useMemo(() => {
    const day = weekday(now, tz);
    return (blocks ?? []).filter((b) => b.enabled && b.days.includes(day)).sort((a, b) => a.start_min - b.start_min);
  }, [blocks, Math.floor((now + tz) / 86400), tz]);

  const nowMin = (now - midnight) / 60;
  const tech = on ? [
    on.width && on.height ? `${on.width}×${on.height}` : null, on.video_codec, on.audio_codec,
    `Entry #${on.id}`, on.media_id ? `Media #${on.media_id}` : null,
  ].filter(Boolean) as string[] : [];
  const elapsed = on ? Math.min(on.duration, Math.max(0, now - on.start)) : 0;
  const pct = on && on.duration > 0 ? (elapsed / on.duration) * 100 : 0;


  return (
    <div className="bb-body">
        {/* 1. What's on now */}
        <section className="bb-hero" aria-labelledby="bb-now-title">
          <div className="bb-hero__media">
            <Still mediaId={on?.media_id ?? null} label={on?.block ?? ""} className="bb-hero__still" />
            {on && <div className="bb-tech">{tech.map((t) => <span key={t}>{t}</span>)}</div>}
          </div>
          <div className="bb-hero__copy">
            <div className="bb-eyebrow">
              <span className="bb-live"><span className="bb-dot" aria-hidden="true" />{on ? "On air now" : "Stand by"}</span>
              {on && <span className="bb-label bb-label--ink">{KIND_LABEL[on.kind]}{!on.series_title && on.year ? ` · ${on.year}` : ""}</span>}
              {on?.block && <span className="bb-label">{on.block}</span>}
              {on && <span className="bb-label bb-hero__window">{hm(on.start, tz)} → {hm(on.end, tz)}</span>}
            </div>
            <h1 className="bb-hero__title" id="bb-now-title">
              {on ? showName(on) : status ? "Off the air" : "Acquiring signal…"}
            </h1>
            {on && subline(on) && <p className="bb-hero__sub">{subline(on)}</p>}
            {on?.info && <p className="bb-hero__info">{synopsis(on)}</p>}
            {on && (
              <div className="bb-progress">
                <div className="bb-progress__bar" role="progressbar" aria-label="Time through this program"
                     aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)}>
                  <span style={{ width: `${pct}%` }} />
                </div>
                <dl className="bb-readouts">
                  <div><dt>Elapsed</dt><dd>{hms(elapsed)}</dd></div>
                  <div className="is-key"><dt>Remaining</dt><dd>{hms(on.duration - elapsed)}</dd></div>
                  <div><dt>Slot length</dt><dd>{hms(on.duration)}</dd></div>
                </dl>
              </div>
            )}
            {on?.reason && (
              <p className="bb-reason"><span className="bb-label">Why this is on</span>{on.reason}</p>
            )}
            {!on && status && <p className="bb-hero__info">Nothing is scheduled right now. Check the Guide or rebuild the schedule in Settings.</p>}
          </div>
        </section>

        {/* 2. What's next, then the rest of the evening */}
        <section className="bb-next" aria-label="Coming up">
          {next ? (
            <article className="bb-next__main">
              <Still mediaId={next.media_id} label="" className="bb-next__still" />
              <div className="bb-next__copy">
                <div className="bb-eyebrow">
                  <span className="bb-label bb-label--accent">Up next</span>
                  <span className="bb-label">{until(next.start - now)}</span>
                </div>
                <time className="bb-next__time">{hm(next.start, tz)}</time>
                <h2 className="bb-next__title">{showName(next)}</h2>
                {subline(next) && <p className="bb-next__sub">{subline(next)}</p>}
                {next.info && <p className="bb-next__info">{synopsis(next)}</p>}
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
              {today.map((b) => {
                const live = nowMin >= b.start_min && nowMin < b.end_min;
                const past = nowMin >= b.end_min;
                const fill = live ? ((nowMin - b.start_min) / (b.end_min - b.start_min)) * 100 : past ? 100 : 0;
                return (
                  <li key={b.id} className={`bb-seg ${live ? "is-live" : ""} ${past ? "is-past" : ""}`}
                      style={{ flexGrow: b.end_min - b.start_min, ["--block" as string]: b.color ?? undefined }}>
                    <span className="bb-seg__bar" aria-hidden="true"><span style={{ width: `${fill}%` }} /></span>
                    <span className="bb-seg__time">{minToTime(b.start_min)}–{minToTime(b.end_min)}</span>
                    <span className="bb-seg__name">{b.name}{live && <span className="bb-sr"> (on now)</span>}</span>
                    {b.notes && <span className="bb-seg__notes">{b.notes}</span>}
                  </li>
                );
              })}
            </ol>
          </section>
        )}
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
  return (
    <div className="bb-mode" role="group" aria-label="Appearance">
      {MODES.map((m) => (
        <button key={m.value} type="button" aria-pressed={mode === m.value} aria-label={m.label} title={m.label}
                onClick={() => { setMode(m.value); setBoardMode(m.value); }}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d={m.icon} /></svg>
        </button>
      ))}
    </div>
  );
}

/** The /board frame: logo, a pill for every section, what's on (away from On Air), and the station clock. */
export function BoardShell({ route, routes, icons, children }: {
  route: string; routes: readonly { id: string; label: string }[]; icons: Record<string, string>; children: ReactNode;
}) {
  const { status, linkOk, tz } = useStation();
  const now = useTick(1000);
  const name = status?.station.name ?? "UHF 13";
  const channel = status?.station.channel ?? 13;
  const on = status?.on_air ?? null;
  const label = routes.find((r) => r.id === route)?.label ?? "";

  useEffect(() => {
    document.title = route === "onair" && on ? `${showName(on)} · ${name}` : `${label} · ${name}`;
  }, [route, on?.id, name, label]);

  return (
    <div className="board">
      <header className="bb-top">
        <a className="bb-logo" href="#/onair" aria-label={`${name}, On Air`}>
          <span>{name.replace(/\s*\d+\s*$/, "") || "UHF"}</span><b>{pad(channel)}</b>
        </a>
        <nav className="bb-nav" aria-label="Sections">
          {routes.map((r) => (
            <a key={r.id} href={`#/${r.id}`} className={`bb-pill ${r.id === route ? "bb-pill--on" : ""}`}
               aria-current={r.id === route ? "page" : undefined}>
              {r.id === "onair"
                ? <span className="bb-dot" aria-hidden="true" />
                : <svg viewBox="0 0 24 24" aria-hidden="true"><path d={icons[r.id]} /></svg>}
              {r.label}
            </a>
          ))}
        </nav>
        {route !== "onair" && (
          <a className="bb-mini" href="#/onair">
            <span className="bb-label"><span className="bb-dot" aria-hidden="true" /> On air</span>
            <span className="bb-mini__title">{on ? showName(on) : status ? "Off the air" : "Connecting…"}</span>
          </a>
        )}
        <ModeSwitch />
        <div className="bb-time">
          <span className="bb-label">{linkOk ? `Channel ${channel} · Station time` : "No link to the station"}</span>
          <time className="bb-time__clock">{status ? hmsClock(now, tz).slice(0, 5) : "--:--"}</time>
        </div>
      </header>
      <main className={`bb-main bb-main--${route}`}>{children}</main>
    </div>
  );
}
