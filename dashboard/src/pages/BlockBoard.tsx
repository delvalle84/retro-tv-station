// Block Board, served at /board: today's programming blocks as cards, the live program featured beside them
// with its rundown, and a timeline of where the day is. A light, print-like layout (see board.css).
// It replaces the On Air screen only; the other tabs open the regular console.
import { useEffect, useMemo, useState } from "react";
import { api, type Block, type Entry } from "../api";
import { hm, hmsClock, minToTime, pad, stationDate, stationMidnight } from "../format";
import { useStation, useTick } from "../station";
import "../board.css";

/** Today's weekday in the blocks' numbering (Mon = 0). */
const weekday = (ts: number, tz: number) => (stationDate(ts, tz).getUTCDay() + 6) % 7;

function Still({ mediaId, label }: { mediaId: number | null; label: string }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [mediaId]);
  if (mediaId == null || failed) {
    return (
      <div className="bb-still bb-still--empty" aria-hidden="true">
        <span className="bb-still__mark">UHF<b>13</b></span>
        <span className="bb-still__label">{label}</span>
      </div>
    );
  }
  return <img className="bb-still" src={api.thumbUrl(mediaId)} alt="" loading="lazy" onError={() => setFailed(true)} />;
}

/** The rundown: each entry from now on, with back-to-back commercials folded into one "Ads" row. */
function rundown(entries: Entry[], from: number, nextProgramId: number | null, max = 5) {
  const rows: { key: string; start: number; title: string; now: boolean }[] = [];
  for (const e of entries) {
    if (e.end <= from) continue;
    const prev = rows[rows.length - 1];
    if (e.kind === "commercial" && prev?.title === "Ads") continue;
    const title = e.kind === "commercial" ? "Ads"
      : e.kind === "bumper" ? "Station ID (UHF 13)"
      : e.kind === "slate" ? "Stand by"
      : `${e.series_title ?? e.title}${e.id === nextProgramId ? " (Next)" : ""}`;
    rows.push({ key: `e${e.id}`, start: e.start, title, now: e.start <= from });
    if (rows.length >= max) break;
  }
  return rows;
}

export function BlockBoard() {
  const { status, linkOk, tz } = useStation();
  const now = useTick(1000);
  const [blocks, setBlocks] = useState<Block[] | null>(null);
  const [entries, setEntries] = useState<Entry[]>([]);
  const name = status?.station.name ?? "UHF 13";
  const channel = status?.station.channel ?? 13;
  const on = status?.on_air ?? null;
  const midnight = stationMidnight(now, tz);

  useEffect(() => { document.title = `${name} · Block Board`; }, [name]);
  useEffect(() => { api.blocks().then(setBlocks).catch(() => setBlocks([])); }, []);
  // Today's schedule (plus the small hours after midnight), refreshed whenever the program on air changes.
  useEffect(() => {
    if (!status) return;
    api.guide(midnight, 30).then((g) => setEntries(g.entries)).catch(() => {});
  }, [status?.on_air?.id, midnight, !!status]);

  const today = useMemo(() => {
    const day = weekday(now, tz);
    return (blocks ?? [])
      .filter((b) => b.enabled && b.days.includes(day))
      .sort((a, b) => a.start_min - b.start_min);
  }, [blocks, Math.floor((now + tz) / 86400), tz]);

  const nowMin = (now - midnight) / 60;
  const current = today.find((b) => nowMin >= b.start_min && nowMin < b.end_min) ?? null;
  const rows = rundown(entries, now, status?.next_program?.id ?? null);

  // The first program aired in a block today gives the block card its picture.
  const stillFor = (b: Block) => {
    const e = entries.find((x) => x.block === b.name && x.kind === "program" && x.media_id != null);
    return e?.media_id ?? null;
  };
  const countFor = (b: Block) => new Set(entries.filter((x) => x.block === b.name && x.kind === "program").map((x) => x.id)).size;

  // Timeline: from the first block's start to the last one's end (the whole day if there are none).
  const span = today.length
    ? { start: today[0].start_min, end: Math.max(...today.map((b) => b.end_min)) }
    : { start: 0, end: 1440 };
  const ticks = [...new Set([span.start, ...today.flatMap((b) => [b.start_min, b.end_min])])].sort((a, b) => a - b);
  const pos = (m: number) => Math.min(100, Math.max(0, ((m - span.start) / (span.end - span.start)) * 100));

  return (
    <div className="board">
      <header className="bb-top">
        <a className="bb-logo" href="#/onair" aria-label={name}>
          <span>{name.replace(/\s*\d+\s*$/, "") || "UHF"}</span><b>{pad(channel)}</b>
        </a>
        <span className="bb-rule" aria-hidden="true" />
        <nav className="bb-nav" aria-label="Sections">
          <a className="bb-pill bb-pill--on" href="#/onair" aria-current="page"><span className="bb-dot" aria-hidden="true" />On Air</a>
          <a className="bb-pill" href="#/guide">
            <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 2h3v3H2zM6.5 2h3v3h-3zM11 2h3v3h-3zM2 6.5h3v3H2zM6.5 6.5h3v3h-3zM11 6.5h3v3h-3zM2 11h3v3H2zM6.5 11h3v3h-3zM11 11h3v3h-3z" /></svg>
            Guide
          </a>
        </nav>
        <span className="bb-rule bb-rule--wide" aria-hidden="true" />
        <div className="bb-now">
          <span className="bb-label">Now playing</span>
          <span className="bb-now__title">{on ? on.series_title ?? on.title : status ? "Off the air" : "Acquiring signal…"}</span>
        </div>
        <span className="bb-rule" aria-hidden="true" />
        <div className="bb-time">
          <span className="bb-label">{linkOk ? "Station time" : "No link"}</span>
          <time className="bb-time__clock">{status ? hmsClock(now, tz).slice(0, 5) : "--:--"}</time>
        </div>
      </header>

      <main className="bb-body">
        <section className="bb-blocks" aria-labelledby="bb-today">
          <h2 className="bb-label bb-label--lg" id="bb-today">Today on {name}</h2>
          {blocks == null && <p className="bb-empty">Loading today's blocks…</p>}
          {blocks != null && today.length === 0 && (
            <p className="bb-empty">No blocks are set for today. Add one under Blocks and it shows up here.</p>
          )}
          {today.map((b, i) => {
            const live = b === current;
            const count = countFor(b);
            return (
              <article key={b.id} className={`bb-card ${live ? "is-live" : ""}`} style={{ ["--block" as string]: b.color ?? undefined }}>
                <div className="bb-card__copy">
                  <div className="bb-card__meta">
                    <span className="bb-card__num">{pad(i + 1)}</span>
                    <span>{minToTime(b.start_min)} – {minToTime(b.end_min)}</span>
                    {live && <span className="bb-tag"><span className="bb-dot" aria-hidden="true" />Live</span>}
                  </div>
                  <h3 className="bb-card__title">{b.name}</h3>
                  <p className="bb-card__desc">
                    {b.notes?.trim() || (count ? `${count} program${count === 1 ? "" : "s"} today.` : "Programs to be picked.")}
                  </p>
                </div>
                <Still mediaId={stillFor(b)} label={b.name} />
              </article>
            );
          })}
        </section>

        <aside className="bb-feature" aria-labelledby="bb-feature-title">
          <div className="bb-label bb-label--lg bb-feature__eyebrow">
            <span className="bb-dot" aria-hidden="true" />Featured — {on ? "Live" : "Stand by"}
          </div>
          <h2 className="bb-feature__title" id="bb-feature-title">{on ? on.series_title ?? on.title : "Off the air"}</h2>
          <Still mediaId={on?.media_id ?? null} label={on?.block ?? "On air"} />

          <ol className="bb-rundown">
            {rows.map((r) => (
              <li key={r.key} className={r.now ? "is-now" : ""}>
                <time>{hm(r.now ? now : r.start, tz)}</time>
                <span className="bb-rundown__title">{r.title}</span>
                {r.now && <span className="bb-tag bb-tag--solid"><span className="bb-dot" aria-hidden="true" />Now</span>}
              </li>
            ))}
            {status && rows.length === 0 && <li><span className="bb-rundown__title">Nothing else scheduled today.</span></li>}
          </ol>

          <div className="bb-day">
            <h3 className="bb-label bb-label--lg">Where we are today</h3>
            <div className="bb-track" role="img"
                 aria-label={`${minToTime(Math.floor(nowMin))}, ${Math.round(pos(nowMin))}% through today's blocks`}>
              <span className="bb-track__fill" style={{ width: `${pos(nowMin)}%` }} />
              {ticks.slice(1, -1).map((m) => <span key={m} className="bb-track__tick" style={{ left: `${pos(m)}%` }} />)}
              {nowMin >= span.start && nowMin <= span.end && (
                <span className="bb-track__pin" style={{ left: `${pos(nowMin)}%` }} />
              )}
            </div>
            <div className="bb-scale">
              {ticks.map((m) => <span key={m} style={{ left: `${pos(m)}%` }}>{minToTime(m)}</span>)}
            </div>
          </div>
        </aside>
      </main>
    </div>
  );
}
