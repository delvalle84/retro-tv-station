// TV Guide: one column per day on a shared time ruler, like a printed weekly listings grid.
import { Cast, story } from "./Credits";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type Entry, type Guide, type Media } from "../api";
import { dayHm, dur, episodeLabel, hm, KIND_LABEL, pad, shortDate, stationMidnight } from "../format";
import { useStation, useTick } from "../station";
import { Drawer, Empty, Field, MediaPicker, Segmented } from "../ui";

const PX_PER_MIN = 2;
const DAY_PX = 24 * 60 * PX_PER_MIN;

interface Item {
  key: string;
  start: number;
  end: number;
  entries: Entry[];
  isBreak: boolean;
}

function groupItems(entries: Entry[]): Item[] {
  const items: Item[] = [];
  for (const e of entries) {
    const isBreak = !(e.kind === "program" || e.kind === "short" || e.kind === "off_air");
    const prev = items[items.length - 1];
    if (isBreak && prev?.isBreak && Math.abs(prev.end - e.start) < 1) {
      prev.end = e.end;
      prev.entries.push(e);
    } else {
      items.push({ key: `e${e.id}`, start: e.start, end: e.end, entries: [e], isBreak });
    }
  }
  return items;
}

export function GuidePage() {
  const { tz, status, serverNow } = useStation();
  const [days, setDays] = useState<"2" | "3" | "7">("3");
  const [guide, setGuide] = useState<Guide | null>(null);
  const [selected, setSelected] = useState<Item | null>(null);
  const [scheduling, setScheduling] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const scrolled = useRef(false);
  const now = useTick(15000);

  const dayStart = status ? stationMidnight(serverNow(), tz) : 0;

  const load = useCallback(async () => {
    if (!status) return;
    const g = await api.guide(dayStart, Number(days) * 24);
    setGuide(g);
  }, [dayStart, days, !!status]);

  useEffect(() => { load(); const t = setInterval(load, 30000); return () => clearInterval(t); }, [load]);

  // Where the grid starts on the page, so phone CSS can size it to end just above the bottom tab bar.
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const measure = () => el.style.setProperty("--guide-top", `${el.getBoundingClientRect().top + window.scrollY}px`);
    measure();
    const ro = new ResizeObserver(measure);
    if (el.parentElement) ro.observe(el.parentElement);
    window.addEventListener("resize", measure);
    return () => { ro.disconnect(); window.removeEventListener("resize", measure); };
  }, [!!guide]);

  const scrollToNow = useCallback((smooth = true) => {
    const el = scroller.current;
    if (!el) return;
    el.scrollTo({ top: Math.max(0, ((serverNow() - dayStart) / 60 - 60) * PX_PER_MIN), behavior: smooth ? "smooth" : "auto" });
  }, [dayStart, serverNow]);

  useEffect(() => {
    if (guide && !scrolled.current) { scrolled.current = true; requestAnimationFrame(() => scrollToNow(false)); }
  }, [guide, scrollToNow]);

  const columns = useMemo(() => {
    if (!guide) return [];
    const items = groupItems(guide.entries);
    return Array.from({ length: Number(days) }, (_, i) => {
      const start = dayStart + i * 86400;
      const end = start + 86400;
      return { start, end, items: items.filter((it) => it.end > start && it.start < end) };
    });
  }, [guide, days, dayStart]);

  // Legend lists real programming blocks (and overrides) only; default dayparts stay neutral.
  const blockNames = useMemo(() => {
    const s = new Set<string>();
    guide?.entries.forEach((e) => e.block && (guide.block_colors[e.block] || e.locked) && s.add(e.block));
    return [...s];
  }, [guide]);

  const refreshAll = () => { load(); setSelected(null); };

  if (!status) return <div className="loading">Acquiring signal…</div>;

  return (
    <div className="guide-page">
      <div className="toolbar">
        <Segmented label="Days shown" value={days} onChange={setDays}
                   options={[{ value: "2", label: "2 days" }, { value: "3", label: "3 days" }, { value: "7", label: "Week" }]} />
        <button type="button" onClick={() => scrollToNow()}>Jump to now</button>
        <button type="button" className="primary" onClick={() => setScheduling(true)}>Schedule a program</button>
        <div className="legend" aria-label="Programming blocks">
          {blockNames.map((b) => (
            <span key={b} className="legend-item"><i style={{ background: blockColor(b, guide?.block_colors, true) }} />{b}</span>
          ))}
        </div>
      </div>

      {!guide ? <div className="loading">Loading guide…</div> : guide.entries.length === 0 ? (
        <Empty title="No schedule yet">Rescan the library, then rebuild the schedule from On Air.</Empty>
      ) : (
        <div className="guide" ref={scroller} style={{ ["--days" as string]: days }}>
          <div className="guide-head">
            <div className="ruler-head" />
            {columns.map((c) => (
              <div key={c.start} className={`day-head ${now >= c.start && now < c.end ? "today" : ""}`}>
                {now >= c.start && now < c.end ? "Today · " : ""}{shortDate(c.start + 3600, tz)}
              </div>
            ))}
          </div>
          <div className="guide-body" style={{ height: DAY_PX }}>
            <div className="ruler">
              {Array.from({ length: 24 }, (_, h) => (
                <div key={h} className="hour" style={{ top: h * 60 * PX_PER_MIN }}>{pad(h)}:00</div>
              ))}
            </div>
            {columns.map((c) => (
              <div key={c.start} className="day-col">
                {Array.from({ length: 48 }, (_, i) => (
                  <div key={i} className={`gridline ${i % 2 ? "half" : ""}`} style={{ top: i * 30 * PX_PER_MIN }} />
                ))}
                {c.items.map((it) => {
                  const top = (Math.max(it.start, c.start) - c.start) / 60 * PX_PER_MIN;
                  const height = (Math.min(it.end, c.end) - Math.max(it.start, c.start)) / 60 * PX_PER_MIN;
                  const e = it.entries[0];
                  const onAir = now >= it.start && now < it.end;
                  if (it.isBreak) {
                    return (
                      <button key={it.key} type="button" className="g-break" style={{ top, height }}
                              title={`Break · ${it.entries.length} items · ${dur(it.end - it.start)}`}
                              onClick={() => setSelected(it)} aria-label={`Break at ${hm(it.start, tz)}`} />
                    );
                  }
                  return (
                    <button key={it.key} type="button"
                            className={`g-item ${height < 15 ? "micro" : height < 30 ? "tiny" : ""} ${onAir ? "on-air" : ""} ${e.locked ? "locked" : ""} ${e.kind === "off_air" ? "off-air" : ""} ${it.end <= now ? "past" : ""}`}
                            style={{ top, height, ["--block" as string]: blockColor(e.block, guide.block_colors, true) }}
                            title={`${hm(e.start, tz)} ${e.title} · ${dur(e.duration)}`}
                            onClick={() => setSelected(it)}>
                      <span className="g-time mono">{hm(e.start, tz)}{e.locked ? " ◆" : ""}</span>
                      <span className="g-title">{e.title}</span>
                      {height >= 52 && (
                        <span className="g-sub mono">
                          {e.series_title ? `${episodeLabel(e)} · ` : ""}{e.kind === "short" ? "Short · " : ""}{dur(e.duration)}
                        </span>
                      )}
                    </button>
                  );
                })}
                {now >= c.start && now < c.end && (
                  <div className="now-line" style={{ top: (now - c.start) / 60 * PX_PER_MIN }}><span>NOW</span></div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {selected && <Inspector item={selected} onClose={() => setSelected(null)} onChanged={refreshAll} />}
      {scheduling && <ScheduleDrawer onClose={() => setScheduling(false)} onDone={() => { setScheduling(false); load(); }} />}
    </div>
  );
}

const PALETTE = ["#ffb238", "#3cc4bd", "#ef4130", "#8cc152", "#6c8ff0", "#c86dd7"];

const NEUTRAL = "#5a6370";
const OVERRIDE = "#f2681d";

/** Color for a block name. In the guide (`strict`), only defined blocks get color. */
export function blockColor(name: string | null, colors?: Record<string, string>, strict = false): string {
  if (!name) return strict ? NEUTRAL : PALETTE[0];
  if (colors?.[name]) return colors[name];
  if (name === "Manual Override" || name === "Director's Pick") return OVERRIDE;
  if (strict) return NEUTRAL;
  let h = 0;
  for (const ch of name) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return PALETTE[h % PALETTE.length];
}

function Inspector({ item, onClose, onChanged }: { item: Item; onClose: () => void; onChanged: () => void }) {
  const { tz, act, serverNow } = useStation();
  const [replacing, setReplacing] = useState(false);
  const listed = item.entries[0];
  const [full, setFull] = useState<Entry | null>(null);      // with its cast, which the guide's list leaves out
  useEffect(() => { let current = true; api.entry(listed.id).then((x) => current && setFull(x), () => undefined); return () => { current = false; }; }, [listed.id]);
  const e = full && full.media_id === listed.media_id ? { ...listed, credits: full.credits } : listed;
  const now = serverNow();
  const isFuture = e.start > now;
  const onAir = now >= e.start && now < e.end;

  if (item.isBreak) {
    return (
      <Drawer title="Commercial break" onClose={onClose}>
        <p className="mono dim">{dayHm(item.start, tz)} → {hm(item.end, tz)} · {dur(item.end - item.start)}</p>
        <ol className="break-list">
          {item.entries.map((x) => (
            <li key={x.id}>
              <span className="mono">{hm(x.start, tz)}</span>
              <span>{x.title}<span className="sub">{KIND_LABEL[x.kind]} · {x.reason}</span></span>
              <span className="mono dim">{dur(x.duration)}</span>
            </li>
          ))}
        </ol>
      </Drawer>
    );
  }

  if (e.kind === "off_air") {
    return (
      <Drawer title="Off the air" onClose={onClose}>
        <p className="mono dim">{dayHm(e.start, tz)} → {hm(e.end, tz)} · {dur(e.duration)}</p>
        <p>The station signs off for the night. Change the hours, or stay on all night, in <a href="#/settings?tab=night">Settings</a>.</p>
      </Drawer>
    );
  }

  const replaceWith = async (m: Media) => {
    const r = await act(`Scheduled ${m.title}`, () => api.override(m.id, onAir ? undefined : e.start));
    if (r) onChanged();
  };

  return (
    <Drawer title={e.title} onClose={onClose}>
      <div className="inspector">
        <div className="kind">{KIND_LABEL[e.kind]}{e.series_title ? ` · ${e.series_title} ${episodeLabel(e)}` : ""}{e.year ? ` · ${e.year}` : ""}</div>
        <dl className="kv">
          <dt>Airs</dt><dd className="mono">{dayHm(e.start, tz)} → {hm(e.end, tz)}</dd>
          <dt>Length</dt><dd className="mono">{dur(e.duration)}</dd>
          {!!e.credits?.director.length && <><dt>Director</dt><dd>{e.credits.director.join(", ")}</dd></>}
          <dt>Block</dt><dd>{e.block ?? "—"}</dd>
          <dt>Source</dt><dd>{e.source === "director" ? "AI director's pick" : e.source !== "generator" ? "Manual override" : "Programming generator"}{e.locked ? " · locked" : ""}</dd>
        </dl>
        {e.info && <p className="synopsis">{story(e).plot}</p>}
        <Cast entry={e} />
        <div className="reason"><span className="label">Why this is on</span>{e.reason ?? "No reason recorded."}</div>

        {replacing ? (
          <>
            <div className="label">Replace with… {onAir ? "(starts immediately)" : `(at ${hm(e.start, tz)})`}</div>
            <MediaPicker onPick={replaceWith} />
            <button type="button" className="ghost" onClick={() => setReplacing(false)}>Cancel</button>
          </>
        ) : (
          <div className="action-stack">
            {(isFuture || onAir) && <button type="button" onClick={() => setReplacing(true)}>{onAir ? "Interrupt with…" : "Replace with…"}</button>}
            {isFuture && e.source === "generator" && (
              <button type="button" onClick={async () => {
                await act(e.locked ? "Unlocked" : "Locked: survives rebuilds", () => api.lockEntry(e.id, !e.locked));
                onChanged();
              }}>{e.locked ? "Unlock" : "Lock in place"}</button>
            )}
            {(isFuture || e.source !== "generator") && (
              <button type="button" onClick={async () => {
                if (!confirm(e.source !== "generator" ? "Remove this and go back to what was scheduled?" : "Drop this program and re-plan from here?")) return;
                await act(e.source !== "generator" ? "Back to the schedule" : "Re-planned", () => api.removeEntry(e.id), (r) => `${r.scheduled} entries`);
                onChanged();
              }}>{e.source !== "generator" ? "Back to the schedule" : "Drop & re-plan"}</button>
            )}
            {e.media_id != null && (
              <button type="button" onClick={async () => {
                if (!confirm(`Don't air "${e.title}" for 30 days, and rebuild the schedule?`)) return;
                await act("Held for 30 days", () => api.patchMedia(e.media_id!, { hold_days: 30 }));
                await act("Schedule rebuilt", api.regenerate, (r) => `${r.scheduled} entries`);
                onChanged();
              }}>Don't repeat for 30 days</button>
            )}
          </div>
        )}
      </div>
    </Drawer>
  );
}

/** Station-local "YYYY-MM-DDTHH:MM" <-> epoch seconds. */
const toLocalInput = (ts: number, tz: number) => new Date((ts + tz) * 1000).toISOString().slice(0, 16);
const fromLocalInput = (s: string, tz: number) => Date.parse(`${s}:00Z`) / 1000 - tz;

function ScheduleDrawer({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const { tz, serverNow, act } = useStation();
  const nextSlot = Math.ceil(serverNow() / 1800) * 1800;
  const [when, setWhen] = useState(toLocalInput(nextSlot, tz));
  const [mode, setMode] = useState<"at" | "now">("at");

  const pick = async (m: Media) => {
    const start = mode === "now" ? undefined : fromLocalInput(when, tz);
    const r = await act(`Scheduled ${m.title}`, () => api.override(m.id, start), (x) => `${dayHm(x.start, tz)}, locked`);
    if (r) onDone();
  };

  return (
    <Drawer title="Schedule a program" onClose={onClose}>
      <Segmented label="When" value={mode} onChange={setMode}
                 options={[{ value: "at", label: "At a time" }, { value: "now", label: "Right now" }]} />
      {mode === "at" && (
        <Field label="Start (station time)" hint="Whatever was planned there is re-planned around it.">
          <input type="datetime-local" value={when} step={60} onChange={(e) => setWhen(e.target.value)} />
        </Field>
      )}
      <MediaPicker onPick={pick} kinds="any" />
    </Drawer>
  );
}
