// The settings anyone can change from the dashboard: station identity, schedule rules and library folders.
// Cards show the current values; clicking one opens its form in the drawer, as on Blocks and Library.
// Playback, network and storage are shown but stay in config/station.toml (see station/settings.py).
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api, type AiState, type FolderListing, type JellyfinState, type SettingsChange, type StationSettings } from "../api";
import { useStation } from "../station";
import { Drawer, Field, Panel, Segmented } from "../ui";
import { AiDrawer, modelName, useAi } from "./Ai";
import { CheckForUpdates } from "./Updates";
import { ConnectJellyfin, JellyfinSection, jellyfinSummary, useJellyfin } from "./Jellyfin";

const SLOTS = [10, 15, 20, 30, 60];
export type Section = "station" | "schedule" | "library" | "ai";

type RuleKey = "horizon_hours" | "program_cooldown_hours" | "series_cooldown_hours" | "filler_cooldown_minutes";   // sign-off has its own panel
const RULES: { key: RuleKey; label: string; unit: string; min: number; max: number; hint: string }[] = [
  { key: "horizon_hours", label: "Plan ahead", unit: "hours", min: 6, max: 336,
    hint: "How far ahead the schedule is filled in." },
  { key: "program_cooldown_hours", label: "Wait before repeating a movie", unit: "hours", min: 0, max: 8760,
    hint: "72 hours is three days. If everything has aired recently, the least recent plays." },
  { key: "series_cooldown_hours", label: "Wait between episodes of a show", unit: "hours", min: 0, max: 8760,
    hint: "20 hours is about one a day. Blocks ignore this, so they can run marathons." },
  { key: "filler_cooldown_minutes", label: "Wait before repeating an ad or station ID", unit: "minutes", min: 0, max: 10080,
    hint: "Applies to everything that fills the breaks." },
];

/* ---------- Drawer forms ---------- */

interface EditorProps { settings: StationSettings; focus: string | null; onClose: () => void; onSaved: (s: StationSettings) => void }

/** Drawer around one section's form. Saving sends only what changed, then closes; a refused value keeps it open. */
function SettingsDrawer({ title, focus, change, also, settings, onClose, onSaved, children }: {
  title: string; change: SettingsChange; children: ReactNode; also?: { dirty: boolean; save: () => Promise<boolean> };
} & EditorProps) {
  const { act } = useStation();
  const [busy, setBusy] = useState(false);
  const form = useRef<HTMLFormElement>(null);
  // Land on the setting that was clicked.
  useEffect(() => {
    if (focus) form.current?.querySelector<HTMLElement>(`[name="${focus}"], [data-setting="${focus}"]`)?.focus();
  }, [focus]);
  const changed = Object.values(change).some((fields) => Object.keys(fields ?? {}).length > 0);
  const dirty = changed || !!also?.dirty;
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!dirty || busy) return;
    setBusy(true);
    const ok = !also?.dirty || await also.save();
    const s = !ok ? undefined : changed ? await act(title, () => api.saveSettings(change), () => "saved") : settings;
    setBusy(false);
    if (s) onSaved(s);
  };
  return (
    <Drawer title={title} onClose={onClose}
            footer={<button type="submit" form="settings-form" className="primary" disabled={!dirty || busy}>{busy ? "Saving…" : "Save"}</button>}>
      <form id="settings-form" ref={form} onSubmit={submit}>{children}</form>
    </Drawer>
  );
}

function StationEditor({ settings, ...drawer }: EditorProps) {
  const { station } = settings;
  const [name, setName] = useState(station.name);
  const [channel, setChannel] = useState(String(station.channel));
  const [tagline, setTagline] = useState(station.tagline);
  const change = { station: {
    ...(name !== station.name ? { name } : {}),
    ...(channel !== String(station.channel) ? { channel: Number(channel) } : {}),
    ...(tagline !== station.tagline ? { tagline } : {}),
  } };
  return (
    <SettingsDrawer title="Station" change={change} settings={settings} {...drawer}>
      <Field label="Name"><input name="name" value={name} required maxLength={24} onChange={(e) => setName(e.target.value)} /></Field>
      <Field label="Channel number (branding)"
             hint="Shown in the logo and on the stand-by card. It doesn't tune anything: your TV tunes to whatever your converter outputs, usually 3 or 4.">
        <input name="channel" type="number" inputMode="numeric" required min={1} max={99} step={1} value={channel}
               onChange={(e) => setChannel(e.target.value)} />
      </Field>
      <Field label="Tagline"><input name="tagline" value={tagline} maxLength={80} onChange={(e) => setTagline(e.target.value)} /></Field>
    </SettingsDrawer>
  );
}

function ScheduleEditor({ settings, ...drawer }: EditorProps) {
  const { schedule } = settings;
  const keys = ["slot_minutes", ...RULES.map((r) => r.key)] as ("slot_minutes" | RuleKey)[];
  const [draft, setDraft] = useState(() =>
    Object.fromEntries(keys.map((k) => [k, String(schedule[k])])) as Record<"slot_minutes" | RuleKey, string>);
  const change = { schedule: Object.fromEntries(
    keys.filter((k) => draft[k] !== String(schedule[k])).map((k) => [k, Number(draft[k])])) };
  // A value set by hand in station.toml may not be one of the usual choices.
  const slots = SLOTS.includes(schedule.slot_minutes) ? SLOTS : [...SLOTS, schedule.slot_minutes].sort((a, b) => a - b);
  return (
    <SettingsDrawer title="Schedule rules" change={change} settings={settings} {...drawer}>
      <Field label="Start programs every" hint="Programs start on these marks; ads and station IDs fill the time in between.">
        <select name="slot_minutes" value={draft.slot_minutes} onChange={(e) => setDraft({ ...draft, slot_minutes: e.target.value })}>
          {slots.map((m) => <option key={m} value={m}>{m === 60 ? "Hour" : `${m} minutes`}</option>)}
        </select>
      </Field>
      {RULES.map((r) => (
        <Field key={r.key} label={`${r.label} (${r.unit})`} hint={r.hint}>
          <input name={r.key} type="number" inputMode="decimal" required min={r.min} max={r.max} step="any" value={draft[r.key]}
                 onChange={(e) => setDraft({ ...draft, [r.key]: e.target.value })} />
        </Field>
      ))}
      <p className="dim small">Programs already scheduled stay as they are until the schedule is rebuilt.</p>
    </SettingsDrawer>
  );
}

/** Is `path` inside `folder`? Works for both Windows and Linux paths; Windows ignores upper and lower case. */
function isInside(path: string, folder: string): boolean {
  const windows = /^([a-z]:|\\\\)/i.test(folder);
  const norm = (p: string) => (windows ? p.replace(/\//g, "\\").toLowerCase() : p).replace(/[\\/]+$/, "") + (windows ? "\\" : "/");
  return norm(path).startsWith(norm(folder));
}

/** Browse the station's own drives and folders, so nobody has to type a path. */
function FolderPicker({ taken, onPick, onCancel }: { taken: string[]; onPick: (path: string) => void; onCancel: () => void }) {
  const [at, setAt] = useState<FolderListing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const latest = useRef(0);
  const open = useCallback(async (path: string | null) => {
    const n = ++latest.current;
    setBusy(true);
    try {
      const listing = await api.folders(path);
      if (n === latest.current) { setAt(listing); setError(null); }
    } catch (e) {
      if (n === latest.current) setError((e as Error).message);
    }
    if (n === latest.current) setBusy(false);
  }, []);
  useEffect(() => { open(null); return () => { latest.current++; }; }, [open]);

  const cover = at?.path ? taken.find((t) => isInside(at.path!, t)) : undefined;
  return (
    <div className="folder-picker">
      <div className="folder-at">
        <span className="label">{at?.path ? "You're in" : "Choose a drive or folder on the station"}</span>
        {at?.path && <span className="mono">{at.path}</span>}
        {at?.path && <span className="hint">
          {at.videos === 0 ? "No videos directly in here." : `${at.videos} video${at.videos === 1 ? "" : "s"} directly in here.`} Folders inside it are included too.
        </span>}
      </div>
      {error && <p className="folder-error small" role="alert">{error}</p>}
      <ul className="folder-list" aria-busy={busy}>
        {at?.path && <li><button type="button" onClick={() => open(at.parent)}>← Back</button></li>}
        {at?.folders.map((f) => <li key={f.path}><button type="button" onClick={() => open(f.path)}>{f.name}<span aria-hidden="true">›</span></button></li>)}
        {at?.path && at.folders.length === 0 && <li className="hint">No folders inside this one.</li>}
      </ul>
      {cover && <p className="hint">{isInside(cover, at!.path!) ? "This folder is already in your library." : `Already included, because it's inside ${cover}.`}</p>}
      <div className="controls">
        <button type="button" className="primary" disabled={!at?.path || !!cover || busy} onClick={() => onPick(at!.path!)}>Use this folder</button>
        <button type="button" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

/** Everything programs come from: folders on the station, and Jellyfin. One Save covers both. */
function LibraryEditor({ settings, jellyfin, onJellyfin, onJellyfinSaved, ...drawer }: EditorProps & {
  jellyfin: JellyfinState | null; onJellyfin: (s: JellyfinState) => void; onJellyfinSaved: () => void;
}) {
  const { act } = useStation();
  const { library } = settings;
  const [paths, setPaths] = useState(library.paths);
  const [scan, setScan] = useState(library.scan_on_start);
  const [duplicates, setDuplicates] = useState(settings.schedule.duplicates);
  const [cast, setCast] = useState(library.look_up_cast);
  const [picking, setPicking] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [chosen, setChosen] = useState<string[] | null>(null);   // Jellyfin libraries, once touched
  const saved = jellyfin?.connected ? jellyfin.libraries.map((l) => l.id) : [];
  const jellyfinChange = {
    dirty: jellyfin?.connected === true && chosen !== null && (chosen.length !== saved.length || chosen.some((id) => !saved.includes(id))),
    save: async () => {
      const r = await act("Jellyfin", () => api.setJellyfinLibraries(chosen ?? []), (x) => x.summary);
      if (r) { onJellyfin(r.state); setChosen(null); onJellyfinSaved(); }
      return !!r;
    },
  };
  const change = { library: {
    ...(paths.join("\n") !== library.paths.join("\n") ? { paths } : {}),
    ...(scan !== library.scan_on_start ? { scan_on_start: scan } : {}),
    ...(cast !== library.look_up_cast ? { look_up_cast: cast } : {}),
  }, schedule: duplicates !== settings.schedule.duplicates ? { duplicates } : {} };
  if (picking) {
    return (
      <Drawer title="Add a folder" onClose={() => setPicking(false)}>
        <FolderPicker taken={paths} onCancel={() => setPicking(false)} onPick={(p) => { setPaths([...paths, p]); setPicking(false); }} />
      </Drawer>
    );
  }
  if (connecting) {
    return <ConnectJellyfin url={jellyfin?.connected ? jellyfin.url : ""} onClose={() => setConnecting(false)}
                            onConnected={(s) => { onJellyfin(s); setChosen(null); setConnecting(false); }} />;
  }
  return (
    <SettingsDrawer title="Media library" change={change} also={jellyfinChange} settings={settings} {...drawer}>
      <div className="field">
        <span className="label">Folders</span>
        <ul className="folder-paths">
          {paths.map((p) => (
            <li key={p}>
              <span><span className="mono">{p}</span>
                {library.missing.includes(p) && <span className="folder-error small">Can't be found right now. Is the drive connected?</span>}</span>
              <button type="button" className="small" aria-label={`Remove ${p}`} disabled={paths.length === 1}
                      onClick={() => setPaths(paths.filter((x) => x !== p))}>Remove</button>
            </li>
          ))}
        </ul>
        <div><button type="button" onClick={() => setPicking(true)}>Add folder</button></div>
        <span className="hint">
          These are folders on the computer running the station. Videos in a folder you remove go off air at the next
          scan; the files aren't touched.{paths.length === 1 ? " The library needs at least one folder." : ""}
        </span>
      </div>
      <div className="field">
        <span className="label">Look for new files when the station starts</span>
        <div><Segmented label="Look for new files when the station starts" value={scan ? "on" : "off"}
                        options={[{ value: "off", label: "Off" }, { value: "on", label: "On" }]}
                        onChange={(v) => setScan(v === "on")} /></div>
      </div>
      <div className="field">
        <span className="label">Show directors and casts</span>
        <div><Segmented label="Show directors and casts" value={cast ? "on" : "off"} options={[{ value: "off", label: "Off" }, { value: "on", label: "On" }]}
                        onChange={(v) => setCast(v === "on")} /></div>
        <span className="hint">They come from Wikipedia, and the station only sends it titles. It asks slowly, so a big library takes an hour or two the first time.</span>
      </div>
      <JellyfinSection state={jellyfin} chosen={chosen} duplicates={duplicates} onDuplicates={setDuplicates} onChoose={setChosen} onConnect={() => setConnecting(true)}
                       onState={(s) => { onJellyfin(s); setChosen(null); }} />
    </SettingsDrawer>
  );
}

/** One section's form on its own, for the getting-started list. */
export function SetupDrawer({ section, ai, onClose, onSaved, onAi }: {
  section: Section; ai: AiState | null; onClose: () => void; onSaved: (section: Section) => void; onAi: (s: AiState) => void;
}) {
  const [settings, setSettings] = useState<StationSettings | null>(null);
  const [jellyfin, setJellyfin] = useJellyfin();
  useEffect(() => { api.settings().then(setSettings, () => undefined); }, []);
  if (section === "ai") return ai && <AiDrawer state={ai} onClose={onClose} onSaved={(s) => { onAi(s); onSaved(section); }} />;
  if (!settings) return null;
  const editor = { settings, focus: null, onClose, onSaved: () => onSaved(section) };
  if (section === "station") return <StationEditor {...editor} />;
  if (section === "schedule") return <ScheduleEditor {...editor} />;
  return <LibraryEditor {...editor} jellyfin={jellyfin} onJellyfin={setJellyfin} onJellyfinSaved={() => undefined} />;
}

const castSummary = ({ look_up_cast: on, cast: c }: StationSettings["library"]) =>
  !on ? "Off" : c.done < c.total ? `From Wikipedia: ${c.found.toLocaleString()} titles, still looking (${c.done.toLocaleString()} of ${c.total.toLocaleString()})`
    : `From Wikipedia: ${c.found.toLocaleString()} of ${c.total.toLocaleString()} titles`;

/* ---------- Cards ---------- */

/** Current values of one section. Each row opens the drawer on that setting. */
function SettingsCard({ title, rows, onEdit, children }: {
  title: string; rows: { name: string; label: string; value: string; problem?: string | null }[]; onEdit: (focus: string | null) => void; children?: ReactNode;
}) {
  return (
    <Panel title={title} aside={<button type="button" className="small" aria-label={`Edit ${title}`} onClick={() => onEdit(null)}>Edit</button>}>
      <div className="setting-rows">
        {rows.map((r) => (
          <button key={r.name} type="button" className="setting-row" onClick={() => onEdit(r.name)}>
            <span className="setting-label">{r.label}</span><span className="setting-value">{r.value}</span>
            {r.problem && <span className="folder-error small">{r.problem}</span>}
          </button>
        ))}
      </div>
      {children}
    </Panel>
  );
}

/** Read-only: what's set in config/station.toml, in words where the raw value is cryptic. */
export function SystemInfo() {
  const [settings, setSettings] = useState<StationSettings | null>(null);
  useEffect(() => { api.settings().then(setSettings, () => undefined); }, []);   // the cards below report a failure
  if (!settings) return null;
  const { playout, web, storage, version } = settings;
  const access = web.host === "0.0.0.0" || web.host === "::" ? "Any device on your network"
    : web.host === "127.0.0.1" || web.host === "localhost" ? "This computer only" : web.host;
  const rows: [string, string][] = [
    ["Video output", playout.backend === "simulate" ? "Simulated (no picture)" : playout.backend],
    ["Player program", playout.mpv_path],
    ["Fullscreen", playout.fullscreen ? "Yes" : "No"],
    ["Resync when off by", `${playout.drift_tolerance_s} seconds`],
    ["Dashboard open to", access],
    ["Port", String(web.port)],
    ["Data folder", storage.data_dir],
    ["Database size", `${(storage.db_bytes / 1e6).toFixed(1)} MB`],
    ["Software version", version],
  ];
  return (
    <details className="system-info panel">
      <summary>System info</summary>
      <div className="panel-body">
        <dl className="system-grid">
          {rows.map(([k, v]) => <div key={k}><dt className="setting-label">{k}</dt><dd className="setting-value">{v}</dd></div>)}
        </dl>
        <div className="controls system-update"><CheckForUpdates /></div>
        <p className="dim small">To change these, edit <span className="mono">config/station.toml</span> and restart the station.</p>
      </div>
    </details>
  );
}

export function StationSettingsPanels() {
  const { act } = useStation();
  const [settings, setSettings] = useState<StationSettings | null>(null);
  const [error, setError] = useState(false);
  const [editing, setEditing] = useState<{ section: Section; focus: string | null } | null>(null);
  // Saved changes that only show once the schedule is rebuilt or the library rescanned.
  const [rebuild, setRebuild] = useState(false);
  const [rescan, setRescan] = useState(false);
  const [jellyfin, setJellyfin] = useJellyfin();
  const [jellyfinSaved, setJellyfinSaved] = useState(false);
  const [ai, setAi] = useAi();
  useEffect(() => { api.settings().then(setSettings, () => setError(true)); }, []);
  const close = useCallback(() => setEditing(null), []);
  if (error) return <p className="dim">Couldn't load the station settings. Reload the page to try again.</p>;
  if (!settings) return null;

  const { station, schedule, library } = settings;
  const edit = (section: Section) => (focus: string | null) => setEditing({ section, focus });
  const saved = (s: StationSettings) => {
    if (editing?.section === "schedule") setRebuild(true);
    if (s.library.paths.join("\n") !== library.paths.join("\n")) setRescan(true);
    if (s.schedule.duplicates !== schedule.duplicates) setJellyfinSaved(true);
    setSettings(s);
    close();
  };
  const rebuildNow = async () => {
    if (!confirm("Rebuild every program after the one on air now? Manual overrides are kept.")) return;
    if (await act("Schedule rebuild", api.regenerate, (r) => `${r.scheduled} entries`)) { setRebuild(false); setJellyfinSaved(false); }
  };
  const editor = editing && { settings, focus: editing.focus, onClose: close, onSaved: saved };
  return (
    <>
      <div className="settings-grid">
        <SettingsCard title="Station" onEdit={edit("station")} rows={[
          { name: "name", label: "Name", value: station.name },
          { name: "channel", label: "Channel number (branding)", value: String(station.channel) },
          { name: "tagline", label: "Tagline", value: station.tagline || "None" },
        ]} />
        <SettingsCard title="Schedule rules" onEdit={edit("schedule")} rows={[
          { name: "slot_minutes", label: "Start programs every", value: schedule.slot_minutes === 60 ? "Hour" : `${schedule.slot_minutes} minutes` },
          ...RULES.map((r) => ({ name: r.key, label: r.label, value: `${schedule[r.key]} ${r.unit}` })),
        ]}>
          {rebuild && (
            <div className="setting-next">
              <p className="small">Saved. Programs already scheduled still follow the old rules.</p>
              <button type="button" className="attention" onClick={rebuildNow}>Rebuild schedule now</button>
            </div>
          )}
        </SettingsCard>
        <SettingsCard title="Media library" onEdit={edit("library")} rows={[
          { name: "paths", label: "Folders", value: library.paths.join("\n") },
          { name: "scan_on_start", label: "Look for new files at startup", value: library.scan_on_start ? "On" : "Off" },
          { name: "jellyfin", label: "Jellyfin", value: jellyfinSummary(jellyfin),
            problem: jellyfin?.connected && jellyfin.error ? `${jellyfin.error} Its programs stay on the schedule; local files fill in until it's back.` : null },
          { name: "cast", label: "Cast and directors", value: castSummary(library), problem: library.look_up_cast ? library.cast.error : null },
        ]}>
          {jellyfinSaved && jellyfin?.connected && (
            <div className="setting-next">
              <p className="small">Saved. Rebuild the schedule to start using the Jellyfin change now.</p>
              <button type="button" className="attention" onClick={rebuildNow}>Rebuild schedule now</button>
            </div>
          )}
          {rescan && (
            <div className="setting-next">
              <p className="small">Saved. Rescan to pick up the folder changes.</p>
              <button type="button" className="attention" onClick={async () => {
                if (await act("Library scan", api.scan, (r) => r.summary)) setRescan(false);
              }}>Rescan library now</button>
            </div>
          )}
        </SettingsCard>
        <SettingsCard title="AI Director" onEdit={edit("ai")} rows={[
          { name: "service", label: "Service", value: !ai ? "…" : ai.connected ? ai.name : "Not connected" },
          ...(ai?.connected ? [{ name: "model", label: "Model", value: modelName(ai) }] : []),
        ]}>
          <p className="dim small">Programs the station when you ask, plans specials, and writes the program descriptions. The station runs fine without one.</p>
        </SettingsCard>
      </div>
      {editor && editing.section === "station" && <StationEditor {...editor} />}
      {editor && editing.section === "schedule" && <ScheduleEditor {...editor} />}
      {editing?.section === "ai" && ai && <AiDrawer state={ai} onClose={close} onSaved={(s) => { setAi(s); close(); }} />}
      {editor && editing.section === "library" && (
        <LibraryEditor {...editor} jellyfin={jellyfin} onJellyfin={setJellyfin} onJellyfinSaved={() => setJellyfinSaved(true)} />
      )}
    </>
  );
}
