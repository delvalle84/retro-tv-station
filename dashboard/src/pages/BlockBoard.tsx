// Block Board, served at /board: a light, print-like On Air screen (see board.css).
// Reading order is the point: what's on now is the hero, what's next comes second, and today's blocks are a
// compact strip underneath for context. It replaces the On Air screen only; the other tabs open the console.
import { useEffect, useMemo, useState } from "react";
import { api, type Block, type Entry } from "../api";
import { episodeLabel, hm, hmsClock, minToTime, pad, stationDate, stationMidnight } from "../format";
import { useStation, useTick } from "../station";
import "../board.css";

/** Today's weekday in the blocks' numbering (Mon = 0). */
const weekday = (ts: number, tz: number) => (stationDate(ts, tz).getUTCDay() + 6) % 7;

/** "in 12 min", "in 1 h 05 min", or "now". */
function until(sec: number): string {
  const m = Math.max(0, Math.round(sec / 60));
  if (m === 0) return "now";
  return m < 60 ? `in ${m} min` : `in ${Math.floor(m / 60)} h ${pad(m % 60)} min`;
}

const showName = (e: Entry) => e.series_title ?? e.title;
/** The line under a show's name: the episode title and number, or the year for a film. */
function subLine(e: Entry): string {
  const ep = episodeLabel(e);
  const epTitle = e.series_title && e.title !== e.series_title ? e.title.replace(`${e.series_title}: `, "") : "";
  return [epTitle, ep, !ep && e.year ? String(e.year) : ""].filter(Boolean).join(" · ");
}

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
  const { status, linkOk, tz } = useStation();
  const now = useTick(1000);
  const [blocks, setBlocks] = useState<Block[] | null>(null);
  const name = status?.station.name ?? "UHF 13";
  const channel = status?.station.channel ?? 13;
  const on = status?.on_air ?? null;
  const next = status?.next_program ?? null;
  const later = (status?.later ?? []).slice(0, 3);
  const midnight = stationMidnight(now, tz);

  useEffect(() => { document.title = on ? `${showName(on)} · ${name}` : `${name} · On Air`; }, [on?.id, name]);
  useEffect(() => { api.blocks().then(setBlocks).catch(() => setBlocks([])); }, []);

  const today = useMemo(() => {
    const day = weekday(now, tz);
    return (blocks ?? []).filter((b) => b.enabled && b.days.includes(day)).sort((a, b) => a.start_min - b.start_min);
  }, [blocks, Math.floor((now + tz) / 86400), tz]);

  const nowMin = (now - midnight) / 60;
  const elapsed = on ? Math.min(on.duration, Math.max(0, now - on.start)) : 0;
  const pct = on && on.duration > 0 ? (elapsed / on.duration) * 100 : 0;


  return (
    <div className="board">
      <header className="bb-top">
        <a className="bb-logo" href="#/onair" aria-label={name}>
          <span>{name.replace(/\s*\d+\s*$/, "") || "UHF"}</span><b>{pad(channel)}</b>
        </a>
        <nav className="bb-nav" aria-label="Sections">
          <a className="bb-pill bb-pill--on" href="#/onair" aria-current="page"><span className="bb-dot" aria-hidden="true" />On Air</a>
          <a className="bb-pill" href="#/guide">
            <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 2h3v3H2zM6.5 2h3v3h-3zM11 2h3v3h-3zM2 6.5h3v3H2zM6.5 6.5h3v3h-3zM11 6.5h3v3h-3zM2 11h3v3H2zM6.5 11h3v3h-3zM11 11h3v3h-3z" /></svg>
            Guide
          </a>
        </nav>
        <div className="bb-time">
          <span className="bb-label">{linkOk ? `Channel ${channel} · Station time` : "No link to the station"}</span>
          <time className="bb-time__clock">{status ? hmsClock(now, tz).slice(0, 5) : "--:--"}</time>
        </div>
      </header>

      <main className="bb-body">
        {/* 1. What's on now */}
        <section className="bb-hero" aria-labelledby="bb-now-title">
          <Still mediaId={on?.media_id ?? null} label={on?.block ?? ""} className="bb-hero__still" />
          <div className="bb-hero__copy">
            <div className="bb-eyebrow">
              <span className="bb-live"><span className="bb-dot" aria-hidden="true" />{on ? "On air now" : "Stand by"}</span>
              {on?.block && <span className="bb-label">{on.block}</span>}
            </div>
            <h1 className="bb-hero__title" id="bb-now-title">
              {on ? showName(on) : status ? "Off the air" : "Acquiring signal…"}
            </h1>
            {on && subLine(on) && <p className="bb-hero__sub">{subLine(on)}</p>}
            {on?.info && <p className="bb-hero__info">{on.info}</p>}
            {on && (
              <div className="bb-progress">
                <div className="bb-progress__bar" role="progressbar" aria-label="Time through this program"
                     aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)}>
                  <span style={{ width: `${pct}%` }} />
                </div>
                <div className="bb-progress__meta">
                  <span>{hm(on.start, tz)}</span>
                  <b>{Math.max(0, Math.ceil((on.end - now) / 60))} min left</b>
                  <span>{hm(on.end, tz)}</span>
                </div>
              </div>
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
                  <span className="bb-label">{hm(next.start, tz)} · {until(next.start - now)}</span>
                </div>
                <h2 className="bb-next__title">{showName(next)}</h2>
                {subLine(next) && <p className="bb-next__sub">{subLine(next)}</p>}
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
                      style={{ flexGrow: b.end_min - b.start_min }}>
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
      </main>
    </div>
  );
}
