import { useCallback, useEffect, useState } from "react";
import { api, type Collection, type Kind, type Media, type MediaPatch, type Series } from "../api";
import { dayHm, dur, episodeLabel, KIND_LABEL, relDays, shortDate } from "../format";
import { useStation } from "../station";
import { Drawer, Empty, Field, Panel, Segmented, Thumb } from "../ui";

type Tab = "media" | "series" | "collections";
type View = "list" | "grid";

// List or grid is a per-browser preference, like the board's light/dark mode.
const VIEW_KEY = "uhf13.libraryView";
const loadView = (): View => { try { return localStorage.getItem(VIEW_KEY) === "grid" ? "grid" : "list"; } catch { return "list"; } };
const saveView = (v: View) => { try { localStorage.setItem(VIEW_KEY, v); } catch { /* private mode: applies for this visit */ } };

const STATUSES: [string, string][] = [
  ["all", "Any status"], ["available", "Available"], ["offline", "Offline"], ["disabled", "Disabled"], ["held", "On hold"],
];
/** What each status means, shown under the filters when one is picked (and as a tooltip on the option). */
const STATUS_HELP: Record<string, string> = {
  all: "Everything in the library.",
  available: "Available: the file is on its drive and can be scheduled.",
  offline: "Offline: the file is missing from its drive or folder. It keeps its tags, collections and history, and comes back on the next scan if the file returns.",
  disabled: "Disabled: switched off by hand, so it never airs. Turn it back on in its editor.",
  held: "On hold: given a “Don’t repeat for” time, by you in its editor or by the Director. The schedule skips it until the hold ends.",
};

export function LibraryPage() {
  const [tab, setTab] = useState<Tab>("media");
  const [collections, setCollections] = useState<Collection[]>([]);
  const [series, setSeries] = useState<Series[]>([]);
  const [collectionFilter, setCollectionFilter] = useState<number | null>(null);
  const [seriesFilter, setSeriesFilter] = useState<number | null>(null);
  const [view, setView] = useState<View>(loadView);
  const changeView = (v: View) => { setView(v); saveView(v); };

  const reloadMeta = useCallback(() => {
    api.collections().then(setCollections);
    api.series().then(setSeries);
  }, []);
  useEffect(reloadMeta, [reloadMeta]);

  return (
    <div className="library-page">
      <div className="toolbar">
        <Segmented label="Library section" value={tab} onChange={setTab}
                   options={[{ value: "media", label: "Media" }, { value: "series", label: `Series · ${series.length}` },
                             { value: "collections", label: `Collections · ${collections.length}` }]} />
        {tab === "media" && (
          <div className="toolbar-end">
            <Segmented label="Media view" value={view} onChange={changeView}
                       options={[{ value: "list", label: "List" }, { value: "grid", label: "Grid" }]} />
          </div>
        )}
      </div>
      {tab === "media" && (
        <MediaTab view={view} collections={collections} series={series} onMetaChanged={reloadMeta}
                  collectionFilter={collectionFilter} setCollectionFilter={setCollectionFilter}
                  seriesFilter={seriesFilter} setSeriesFilter={setSeriesFilter} />
      )}
      {tab === "series" && (
        <SeriesTab series={series} onChanged={reloadMeta}
                   onOpen={(id) => { setSeriesFilter(id); setCollectionFilter(null); setTab("media"); }} />
      )}
      {tab === "collections" && (
        <CollectionsTab collections={collections} onChanged={reloadMeta}
                        onOpen={(id) => { setCollectionFilter(id); setSeriesFilter(null); setTab("media"); }} />
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------

const PAGE = 60;

function MediaTab({ view, collections, series, onMetaChanged, collectionFilter, setCollectionFilter, seriesFilter, setSeriesFilter }: {
  view: View; collections: Collection[]; series: Series[]; onMetaChanged: () => void;
  collectionFilter: number | null; setCollectionFilter: (v: number | null) => void;
  seriesFilter: number | null; setSeriesFilter: (v: number | null) => void;
}) {
  const { serverNow } = useStation();
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("");
  const [status, setStatus] = useState("all");
  const [sort, setSort] = useState("title");
  const [showOffline, setShowOffline] = useState(false);
  const [showDisabled, setShowDisabled] = useState(false);
  const [items, setItems] = useState<Media[]>([]);
  const [total, setTotal] = useState(0);
  const [hiddenOffline, setHiddenOffline] = useState(0);
  const [hiddenDisabled, setHiddenDisabled] = useState(0);
  const [loading, setLoading] = useState(false);
  const [editing, setEditing] = useState<number | null>(null);

  const load = useCallback(async (offset = 0) => {
    setLoading(true);
    try {
      const r = await api.media({ q, kind, status, include_offline: showOffline ? "true" : "false",
                                  include_disabled: showDisabled ? "true" : "false", sort,
                                  collection_id: collectionFilter, series_id: seriesFilter, limit: PAGE, offset });
      setItems((prev) => (offset ? [...prev, ...r.items] : r.items));
      setTotal(r.total);
      setHiddenOffline(r.hidden_offline ?? 0);
      setHiddenDisabled(r.hidden_disabled ?? 0);
    } finally {
      setLoading(false);
    }
  }, [q, kind, status, showOffline, showDisabled, sort, collectionFilter, seriesFilter]);

  useEffect(() => { const t = setTimeout(() => load(0), 200); return () => clearTimeout(t); }, [load]);

  const now = serverNow();
  return (
    <>
      <div className="filters">
        <input type="search" placeholder="Search titles, series, tags, filenames…" value={q}
               onChange={(e) => setQ(e.target.value)} aria-label="Search library" />
        <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Kind">
          <option value="">All kinds</option>
          <option value="film">Films</option>
          <option value="episode">Show episodes</option>
          {(["short", "commercial", "bumper"] as Kind[]).map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
        </select>
        <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status">
          {STATUSES.map(([v, label]) => <option key={v} value={v} title={STATUS_HELP[v]}>{label}</option>)}
        </select>
        <select value={collectionFilter ?? ""} onChange={(e) => setCollectionFilter(e.target.value ? Number(e.target.value) : null)} aria-label="Collection">
          <option value="">Any collection</option>
          {collections.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
        <select value={seriesFilter ?? ""} onChange={(e) => setSeriesFilter(e.target.value ? Number(e.target.value) : null)} aria-label="Series">
          <option value="">Any series</option>
          {series.map((s) => <option key={s.id} value={s.id}>{s.title}</option>)}
        </select>
        <select value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Sort">
          <option value="title">Sort: Title</option>
          <option value="series">Sort: Series order</option>
          <option value="added">Sort: Recently added</option>
          <option value="last_aired">Sort: Last aired</option>
          <option value="duration">Sort: Longest</option>
        </select>
      </div>
      {status !== "all" && <p className="hint filters-hint">{STATUS_HELP[status]}</p>}

      <Panel title="Media" className="media-panel" aside={
        <span className="mono">
          {total} ITEMS
          {status !== "offline" && (showOffline || hiddenOffline > 0) && (
            <>
              {" · "}
              <button type="button" className="link-button" onClick={() => setShowOffline((v) => !v)}
                      title="Offline files are missing from their drive or folder. They keep their tags and history in case they come back.">
                {showOffline ? "HIDE OFFLINE" : `${hiddenOffline} OFFLINE HIDDEN · SHOW`}
              </button>
            </>
          )}
          {status !== "disabled" && (showDisabled || hiddenDisabled > 0) && (
            <>
              {" · "}
              <button type="button" className="link-button" onClick={() => setShowDisabled((v) => !v)}
                      title="Disabled items never air. They keep their tags and history; enable one again in its editor.">
                {showDisabled ? "HIDE DISABLED" : `${hiddenDisabled} DISABLED HIDDEN · SHOW`}
              </button>
            </>
          )}
        </span>
      }>
        {items.length === 0 && !loading ? <Empty title="Nothing matches">Try clearing a filter.</Empty> : view === "grid" ? (
          <div className="media-grid" role="list" aria-label="Media">
            {items.map((m) => (
              <button key={m.id} type="button" role="listitem" className={`mg-card ${!m.available || !m.enabled ? "dimmed" : ""}`}
                      onClick={() => setEditing(m.id)} title={m.filename}>
                <Thumb mediaId={m.available ? m.id : null} className="mg-thumb" />
                <span className="mg-title">{m.title}</span>
                <span className="mg-sub">
                  {rowMeta(m)}
                </span>
                <span className="mg-meta">{KIND_LABEL[m.kind]} · {dur(m.duration_s)}</span>
                <Badges m={m} now={now} />
              </button>
            ))}
          </div>
        ) : (
          <div className="media-table" role="table" aria-label="Media">
            <div className="mt-row mt-head" role="row">
              <span role="columnheader" /><span role="columnheader">Title</span><span role="columnheader">Kind</span>
              <span role="columnheader">Length</span><span role="columnheader">Last aired</span><span role="columnheader">Status</span>
            </div>
            {items.map((m) => (
              <button key={m.id} type="button" className={`mt-row ${!m.available || !m.enabled ? "dimmed" : ""}`}
                      role="row" onClick={() => setEditing(m.id)}>
                <span role="cell"><Thumb mediaId={m.available ? m.id : null} /></span>
                <span role="cell" className="mt-title">
                  {m.title}
                  {rowMeta(m) && <span className="sub">{rowMeta(m)}</span>}
                </span>
                <span role="cell" className="mt-kind">{KIND_LABEL[m.kind]}</span>
                <span role="cell" className="mono">{dur(m.duration_s)}</span>
                <span role="cell" className="mono dim">{relDays(m.last_aired, now)}</span>
                <span role="cell"><Badges m={m} now={now} /></span>
              </button>
            ))}
          </div>
        )}
        {items.length < total && (
          <div className="load-more"><button type="button" disabled={loading} onClick={() => load(items.length)}>
            {loading ? "Loading…" : `Load more (${total - items.length})`}</button></div>
        )}
      </Panel>

      {editing != null && (
        <MediaEditor id={editing} collections={collections} series={series} onClose={() => setEditing(null)}
                     onSaved={(m) => { setItems((xs) => xs.map((x) => (x.id === m.id ? m : x))); onMetaChanged(); }} />
      )}
    </>
  );
}

/** The line under a title: series, episode and year, leaving out whatever the title already says
 *  (files are named "Title (Year)" and episodes "Show - S01E02 - Title", so most of it usually is). */
function rowMeta(m: Media): string {
  const title = m.title.toLowerCase();
  const ep = episodeLabel(m);
  const parts = [
    m.series_title && !title.includes(m.series_title.toLowerCase()) ? m.series_title : "",
    ep && !title.includes(ep.toLowerCase()) ? ep : "",
    m.year && !title.includes(String(m.year)) ? String(m.year) : "",
  ];
  return parts.filter(Boolean).join(" · ");
}

/** Status badges, shared by the list and the grid. Renders nothing when the item is plain and available. */
function Badges({ m, now }: { m: Media; now: number }) {
  const held = m.hold_until != null && m.hold_until > now;
  if (m.available && m.enabled && !held && !m.probe_error && !m.user_edited) return null;
  return (
    <span className="badges">
      {!m.available && <span className="badge warn">Offline</span>}
      {!m.enabled && <span className="badge">Disabled</span>}
      {held && <span className="badge">Hold</span>}
      {m.probe_error && <span className="badge warn" title={m.probe_error}>Error</span>}
      {m.user_edited && <span className="badge quiet" title="Metadata edited by hand">Edited</span>}
    </span>
  );
}

const HOLD_OPTIONS = [0, 7, 14, 30, 90, 365];

function MediaEditor({ id, collections, series, onClose, onSaved }: {
  id: number; collections: Collection[]; series: Series[]; onClose: () => void; onSaved: (m: Media) => void;
}) {
  const { tz, act, serverNow } = useStation();
  const [m, setM] = useState<Media | null>(null);
  const [form, setForm] = useState<Record<string, string>>({});
  const [cols, setCols] = useState<number[]>([]);
  const [enabled, setEnabled] = useState(true);
  const [hold, setHold] = useState<number | null>(null);
  const [fill, setFill] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    api.mediaItem(id).then((x) => {
      setM(x);
      setForm({
        title: x.title, kind: x.kind, series_title: x.series_title ?? "", season: x.season?.toString() ?? "",
        episode: x.episode?.toString() ?? "", year: x.year?.toString() ?? "", tags: x.tags.join(", "), notes: x.notes ?? "",
      });
      setCols(x.collections);
      setEnabled(x.enabled);
      setFill(x.fill_screen == null ? "" : String(x.fill_screen));
    });
  }, [id]);

  if (!m) return <Drawer title="Loading…" onClose={onClose}><div className="loading">Loading…</div></Drawer>;

  const set = (k: string) => (e: { target: { value: string } }) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const num = (s: string) => (s.trim() === "" ? null : Number(s));
  const now = serverNow();

  const save = async () => {
    setSaving(true);
    // Send only what changed: touching name-derived fields marks the item as hand-edited,
    // which stops future scans from re-reading its filename.
    const patch: MediaPatch = {};
    const title = form.title.trim();
    if (title !== m.title) patch.title = title;
    if (form.kind !== m.kind) patch.kind = form.kind as Kind;
    if (form.series_title.trim() !== (m.series_title ?? "")) patch.series_title = form.series_title.trim();
    if (num(form.season) !== m.season) patch.season = num(form.season);
    if (num(form.episode) !== m.episode) patch.episode = num(form.episode);
    if (num(form.year) !== m.year) patch.year = num(form.year);
    const tags = form.tags.split(",").map((t) => t.trim().toLowerCase()).filter(Boolean);
    if (tags.join("|") !== m.tags.join("|")) patch.tags = tags;
    if ((form.notes || null) !== m.notes) patch.notes = form.notes || null;
    if (enabled !== m.enabled) patch.enabled = enabled;
    if ([...cols].sort().join() !== [...m.collections].sort().join()) patch.collection_ids = cols;
    if (hold !== null) patch.hold_days = hold;
    const fillValue = fill === "" ? null : Number(fill);
    if (fillValue !== m.fill_screen) patch.fill_screen = fillValue;
    if (Object.keys(patch).length === 0) { setSaving(false); onClose(); return; }
    const r = await act("Saved", () => api.patchMedia(m.id, patch));
    setSaving(false);
    if (r) { onSaved(r); onClose(); }
  };

  const footer = (
    <>
      <button type="button" className="primary" disabled={saving} onClick={save}>{saving ? "Saving…" : "Save changes"}</button>
      {m.kind !== "bumper" && m.available && (
        <button type="button" onClick={async () => {
          if (!confirm(`Interrupt the station and play "${m.title}" now?`)) return;
          if (await act("On air now", () => api.override(m.id))) onClose();
        }}>Play now</button>
      )}
    </>
  );

  return (
    <Drawer title="Edit media" onClose={onClose} footer={footer}>
      <div className="editor-head">
        <Thumb mediaId={m.available ? m.id : null} className="large" />
        <div className="mono small dim">
          <div>{m.filename}</div>
          <div>{dur(m.duration_s)} · {m.width}×{m.height} · {m.video_codec}/{m.audio_codec ?? "—"}</div>
          <div>Aired {m.airings}× · last {relDays(m.last_aired, now)}{m.next_scheduled ? ` · next ${dayHm(m.next_scheduled, tz)}` : ""}</div>
        </div>
      </div>

      <Field label="Title"><input value={form.title} onChange={set("title")} /></Field>
      <div className="field-row">
        <Field label="Kind">
          <select value={form.kind} onChange={set("kind")}>
            {(["program", "short", "commercial", "bumper"] as Kind[]).map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
          </select>
        </Field>
        <Field label="Year"><input inputMode="numeric" value={form.year} onChange={set("year")} placeholder="—" /></Field>
      </div>
      <div className="field-row three">
        <Field label="Series">
          <input list="series-names" value={form.series_title} onChange={set("series_title")} placeholder="None" />
          <datalist id="series-names">{series.map((s) => <option key={s.id} value={s.title} />)}</datalist>
        </Field>
        <Field label="Season"><input inputMode="numeric" value={form.season} onChange={set("season")} /></Field>
        <Field label="Episode"><input inputMode="numeric" value={form.episode} onChange={set("episode")} /></Field>
      </div>
      <Field label="Tags" hint="Comma separated, e.g. horror, 1970s, nasa. Blocks can select by tag.">
        <input value={form.tags} onChange={set("tags")} />
      </Field>

      <div className="field">
        <span className="label">Collections</span>
        <div className="chips">
          {collections.length === 0 && <span className="dim small">No collections yet. Create one in the Collections tab.</span>}
          {collections.map((c) => (
            <button key={c.id} type="button" className={`chip-toggle ${cols.includes(c.id) ? "on" : ""}`} aria-pressed={cols.includes(c.id)}
                    onClick={() => setCols((xs) => (xs.includes(c.id) ? xs.filter((x) => x !== c.id) : [...xs, c.id]))}>
              {c.name}
            </button>
          ))}
        </div>
      </div>

      <div className="field-row">
        <Field label="Scheduling">
          <select value={enabled ? "1" : "0"} onChange={(e) => setEnabled(e.target.value === "1")}>
            <option value="1">Eligible to air</option>
            <option value="0">Never schedule</option>
          </select>
        </Field>
        <Field label="Don't repeat for" hint={m.hold_until && m.hold_until > now ? `On hold until ${shortDate(m.hold_until, tz)}` : undefined}>
          <select value={hold ?? ""} onChange={(e) => setHold(e.target.value === "" ? null : Number(e.target.value))}>
            <option value="">{m.hold_until && m.hold_until > now ? "Keep current hold" : "No hold"}</option>
            {HOLD_OPTIONS.map((d) => <option key={d} value={d}>{d === 0 ? "Clear hold" : `${d} days`}</option>)}
          </select>
        </Field>
      </div>
      <Field label="Widescreen on the TV" hint="Only matters for widescreen files. Applies the next time it airs.">
        <select value={fill} onChange={(e) => setFill(e.target.value)}>
          <option value="">{m.series_id ? "As the series or station is set" : "As the station is set"}</option>
          <option value="0">Whole picture, with bars</option>
          <option value="0.5">Halfway</option>
          <option value="1">Fill the screen, sides cropped</option>
        </select>
      </Field>
      <Field label="Notes"><textarea rows={3} value={form.notes} onChange={set("notes")} /></Field>

      {m.user_edited && (
        <button type="button" className="ghost small" onClick={async () => {
          await act("Will re-read metadata from the filename on next scan", () => api.resetMedia(m.id));
        }}>Revert to filename metadata on next scan</button>
      )}

      {m.history && m.history.length > 0 && (
        <div className="field">
          <span className="label">Broadcast history</span>
          <ol className="history mono small">
            {m.history.map((h, i) => (
              <li key={i} className={h.status}>
                <span>{dayHm(h.started_at, tz)}</span><span>{h.status}</span><span className="dim">{h.detail ?? ""}</span>
              </li>
            ))}
          </ol>
        </div>
      )}
    </Drawer>
  );
}

// ---------------------------------------------------------------------------------------------

function SeriesTab({ series, onChanged, onOpen }: { series: Series[]; onChanged: () => void; onOpen: (id: number) => void }) {
  const { act } = useStation();
  if (series.length === 0) {
    return <Empty title="No series detected">Name files like “Show - S01E02” or “Show - Episode 2”, or put them in series/Show Name/.</Empty>;
  }
  return (
    <div className="card-grid">
      {series.map((s) => (
        <div key={s.id} className="card">
          <Thumb mediaId={s.cover_media_id} className="card-thumb" />
          <div className="card-body">
            <div className="card-title">{s.title}</div>
            <div className="mono dim small">{s.episodes} episodes · {dur(s.total_s)}</div>
            <Segmented label={`${s.title} episode order`} value={s.order_mode}
                       onChange={async (v) => { await act(`${s.title}: ${v === "sequential" ? "airs in order" : "shuffled"}`, () => api.patchSeries(s.id, { order_mode: v })); onChanged(); }}
                       options={[{ value: "sequential", label: "In order" }, { value: "shuffle", label: "Shuffle" }]} />
            <button type="button" className="ghost small" onClick={() => onOpen(s.id)}>Show episodes →</button>
          </div>
        </div>
      ))}
    </div>
  );
}

function CollectionsTab({ collections, onChanged, onOpen }: {
  collections: Collection[]; onChanged: () => void; onOpen: (id: number) => void;
}) {
  const { act } = useStation();
  const [name, setName] = useState("");
  const [desc, setDesc] = useState("");

  const create = async () => {
    if (!name.trim()) return;
    if (await act(`Created “${name.trim()}”`, () => api.createCollection(name.trim(), desc.trim() || undefined))) {
      setName(""); setDesc(""); onChanged();
    }
  };

  return (
    <div className="collections">
      <Panel title="New collection">
        <div className="field-row">
          <Field label="Name"><input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Saturday Cartoons"
                                     onKeyDown={(e) => e.key === "Enter" && create()} /></Field>
          <Field label="Description"><input value={desc} onChange={(e) => setDesc(e.target.value)} placeholder="Optional" /></Field>
        </div>
        <button type="button" className="primary" onClick={create} disabled={!name.trim()}>Create collection</button>
      </Panel>
      {collections.length === 0 ? <Empty title="No collections yet">Collections group media for programming blocks: cartoons, NASA footage, 70s ads.</Empty> : (
        <ul className="collection-list">
          {collections.map((c) => (
            <li key={c.id}>
              <div>
                <div className="card-title">{c.name}</div>
                <div className="dim small">{c.description || "—"} · <span className="mono">{c.items} items</span></div>
              </div>
              <div className="row-actions">
                <button type="button" className="small" onClick={() => onOpen(c.id)}>Browse</button>
                <button type="button" className="small" onClick={async () => {
                  const n = prompt("Rename collection", c.name);
                  if (n && n.trim() && n !== c.name) { await act("Renamed", () => api.updateCollection(c.id, n.trim(), c.description)); onChanged(); }
                }}>Rename</button>
                <button type="button" className="small danger" onClick={async () => {
                  if (!confirm(`Delete “${c.name}”? Media stays in the library; blocks using it lose this source.`)) return;
                  await act("Deleted", () => api.deleteCollection(c.id)); onChanged();
                }}>Delete</button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
