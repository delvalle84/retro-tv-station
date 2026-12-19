import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, type Picture, type PictureState, type ScanResult, type TidyRename } from "../api";
import { useStation } from "../station";
import { getPhosphor, PHOSPHORS, setPhosphor, type Phosphor } from "../phosphor";
import { Panel, Segmented } from "../ui";
import { SubtitlePanel } from "./Subtitles";
import { TitleCardPanel } from "./TitleCards";
import { StationSettingsPanels, SystemInfo } from "./StationSettings";
import { UpdatePanel } from "./Updates";
import { NightPanel } from "./Night";
import { BackupPanel } from "./Backup";

function DisplayPanel() {
  const [p, setP] = useState<Phosphor>(getPhosphor);
  return (
    <Panel title="Display">
      <div className="field">
        <span className="label">Phosphor</span>
        <div><Segmented label="Phosphor color" value={p} options={PHOSPHORS}
                        onChange={(v) => { setP(v); setPhosphor(v); }} /></div>
        <span className="hint">The highlight color, like the tube of an old monitor. Saved in this browser only.</span>
      </div>
    </Panel>
  );
}

const SHARPEN: { value: string; label: string }[] = [
  { value: "0", label: "Off" }, { value: "0.3", label: "Low" }, { value: "0.6", label: "Medium" }, { value: "1", label: "High" },
];

const FILLS: { value: string; label: string }[] = [
  { value: "0", label: "Whole" }, { value: "0.5", label: "Halfway" }, { value: "1", label: "Fill" },
];

const SLIDERS: { key: "contrast" | "brightness" | "gamma"; label: string; hint: string }[] = [
  { key: "contrast", label: "Contrast", hint: "Spread between the darkest and brightest parts." },
  { key: "brightness", label: "Brightness", hint: "Lifts or lowers everything, blacks included." },
  { key: "gamma", label: "Gamma", hint: "Mid-grays only: lighter or deeper without touching black and white." },
];

/** CRT picture adjustments. Each change goes straight to the live feed; no restart. */
function PicturePanel() {
  const { act } = useStation();
  const [state, setState] = useState<PictureState | null>(null);
  const [draft, setDraft] = useState<Picture | null>(null);
  const timer = useRef<number>();
  const pending = useRef<Partial<Picture>>({});
  useEffect(() => { api.picture().then((s) => { setState(s); setDraft(s.settings); }); }, []);
  // Keep "what Auto is doing now" and the measuring progress current; leave the controls alone.
  useEffect(() => {
    const id = window.setInterval(() => api.picture().then((s) => setState((old) => old && { ...s, settings: old.settings })), 10000);
    return () => window.clearInterval(id);
  }, []);
  if (!state || !draft) return null;

  const send = async () => {
    const update = pending.current;
    pending.current = {};
    const s = await act("Picture updated", () => api.setPicture(update));
    if (s) { setState(s); setDraft(s.settings); }
  };
  const change = (update: Partial<Picture>, delay = 0) => {
    setDraft({ ...draft, ...update });
    pending.current = { ...pending.current, ...update };
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(send, delay);   // sliders: send once dragging pauses
  };
  // Subtitles, title cards and the night have their own panels and aren't part of this one's reset.
  const { title_card: _on, title_card_style: _style, coming_up: _board, night_show: _show, night_pattern: _pattern, night_sound: _sound,
    subtitle_style: _subStyle, subtitle_size: _subSize, subtitle_height: _subHeight, ...defaults } = state.defaults;
  const isDefault = (Object.keys(defaults) as (keyof typeof defaults)[]).every((k) => draft[k] === defaults[k]);

  return (
    <Panel title="CRT picture and sound" aside={state.live ? "Live" : "Station offline"}>
      <div className="field-grid">
        <div className="field">
          <span className="label">Black &amp; white signal</span>
          <div><Segmented label="Black and white signal" value={draft.black_and_white ? "on" : "off"}
                          options={[{ value: "off", label: "Off" }, { value: "on", label: "On" }]}
                          onChange={(v) => change({ black_and_white: v === "on" })} /></div>
          <span className="hint">Sends no color. On a black-and-white set this removes the fine shimmering dots along edges.</span>
        </div>
        <div className="field">
          <span className="label">Auto picture</span>
          <div><Segmented label="Auto picture" value={draft.auto ? "on" : "off"}
                          options={[{ value: "off", label: "Off" }, { value: "on", label: "On" }]}
                          onChange={(v) => change({ auto: v === "on" })} /></div>
          <span className="hint">
            Evens out each program from its own measured darks and brights, and sharpens HD sources less.
            The settings below then fine-tune on top, for the TV itself.
          </span>
          <AutoStatus state={state} on={draft.auto} />
        </div>
        <div className="field">
          <span className="label">Widescreen programs</span>
          <div><Segmented label="Widescreen programs" value={String(draft.fill)} options={FILLS} onChange={(v) => change({ fill: Number(v) })} /></div>
          <span className="hint">Whole shows everything, with bars above and below. Fill has no bars but loses the sides. Older 4:3 programs fill the screen either way.</span>
        </div>
        {state.program && (
          <div className="field">
            <span className="label">For {state.program.title}{state.program.series ? " (every episode)" : ""}</span>
            <div><Segmented label={`Widescreen for ${state.program.title}`} value={String(state.program.fill ?? "")} options={[{ value: "", label: "Default" }, ...FILLS]}
                            onChange={async (v) => {
                              const s = await act("Picture updated", () => api.setProgramFill(v === "" ? null : Number(v)));
                              if (s) setState(s);
                            }} /></div>
            <span className="hint">On now. Remembered for next time; Default follows the setting above.</span>
          </div>
        )}
        <div className="field">
          <span className="label">Trim recorded black bars</span>
          <div><Segmented label="Trim recorded black bars" value={draft.trim_bars ? "on" : "off"} options={[{ value: "off", label: "Off" }, { value: "on", label: "On" }]}
                          onChange={(v) => change({ trim_bars: v === "on" })} /></div>
          <span className="hint">
            Some files have black bars saved in the picture, so it comes out small on the TV. This cuts them off and shows the rest as large as it fits.
            {state.bars.found > 0 && ` Found in ${state.bars.found.toLocaleString()} title${state.bars.found === 1 ? "" : "s"}.`}
            {state.bars.done < state.bars.total && ` Still looking: ${state.bars.done.toLocaleString()} of ${state.bars.total.toLocaleString()}.`}
          </span>
        </div>
        <div className="field">
          <span className="label">Screen edge margin</span>
          <div><Segmented label="Screen edge margin" value={String(draft.margin)}
                          options={[{ value: "0", label: "Off" }, { value: "5", label: "5%" }, { value: "10", label: "10%" }]}
                          onChange={(v) => change({ margin: Number(v) })} /></div>
          <span className="hint">Old sets hide the outer edge of the picture. This draws it a little smaller, so titles and captions aren't cut off.</span>
        </div>
        <div className="field">
          <span className="label">Volume leveller</span>
          <div><Segmented label="Volume leveller" value={String(draft.leveller)}
                          options={[{ value: "0", label: "Off" }, { value: "1", label: "Normal" }, { value: "2", label: "Loud" }]}
                          onChange={(v) => change({ leveller: Number(v) })} /></div>
          <span className="hint">Brings quiet programs up and loud ads down so they sound alike. Loud also evens out each program, for a small speaker. The sound can skip for a moment when you change it.</span>
        </div>
        <div className="field">
          <span className="label">Sharpening</span>
          <div><Segmented label="Sharpening" value={String(draft.sharpen)} options={SHARPEN}
                          onChange={(v) => change({ sharpen: Number(v) })} /></div>
          <span className="hint">Crisper edges after the analog blur. Too much draws bright halos around outlines. Full HD files don't need it and skip it.</span>
        </div>
        {SLIDERS.map(({ key, label, hint }) => (
          <div className="field" key={key}>
            <label className="label" htmlFor={`pic-${key}`}>{label}
              <span className="mono slider-value">{draft[key] > 0 ? `+${draft[key]}` : draft[key]}</span></label>
            <input id={`pic-${key}`} type="range" min={-30} max={30} step={1} value={draft[key]}
                   onChange={(e) => change({ [key]: Number(e.target.value) }, 200)} />
            <span className="hint">{hint}</span>
          </div>
        ))}
        <div className="field">
          <label className="label" htmlFor="pic-white">White limit
            <span className="mono slider-value">{draft.white_limit >= 100 ? "Off" : `${draft.white_limit}%`}</span></label>
          <input id="pic-white" type="range" min={70} max={100} step={1} value={draft.white_limit}
                 onChange={(e) => change({ white_limit: Number(e.target.value) }, 400)} />
          <span className="hint">
            Keeps the brightest parts below full white; the rest of the picture is untouched. Full white can buzz
            in the sound over the coax hookup. Try 90%, and lower it if bright scenes still buzz.
          </span>
        </div>
      </div>
      <div className="controls">
        <button type="button" disabled={isDefault} onClick={() => change(defaults)}>Reset to normal</button>
      </div>
      <p className="dim small">Changes show on the TV within a second and are kept after restarts.</p>
    </Panel>
  );
}

const signed = (n: number) => (n > 0 ? `+${n}` : String(n));

/** What Auto is doing to the program on air right now, and how much of the library is measured. */
function AutoStatus({ state, on }: { state: PictureState; on: boolean }) {
  const { auto_now: a, measured: m } = state;
  const progress = m.done < m.total ? ` · Measuring the library: ${m.done.toLocaleString()} of ${m.total.toLocaleString()}` : "";
  let now = "Nothing on air to adjust.";
  if (a && !a.measured) now = `${a.title}: not measured yet, shown as is.`;
  else if (a) {
    const parts = [`contrast ${signed(a.contrast)}`, `brightness ${signed(a.brightness)}`, `gamma ${signed(a.gamma)}`];
    if (a.sharpen_scale < 1) parts.push(a.sharpen_scale ? `sharpening ×${a.sharpen_scale}` : "no sharpening (full HD)");
    now = `${a.title}: ${parts.join(", ")}`;
  }
  return <p className={`auto-status mono small ${on ? "" : "off"}`}>{on ? "Now" : "Would apply"} — {now}{progress}</p>;
}

const TABS = [
  { id: "picture", label: "Picture" },
  { id: "screen", label: "On screen" },
  { id: "night", label: "Night" },
  { id: "station", label: "Station" },
  { id: "system", label: "System" },
] as const;
type Tab = (typeof TABS)[number]["id"];

/** The open tab is in the address, so a reload, the back button and links from other pages all land on it. */
function useTab(): Tab {
  const read = (): Tab => {
    const id = new URLSearchParams(window.location.hash.split("?")[1]).get("tab");
    return TABS.find((t) => t.id === id)?.id ?? "picture";
  };
  const [tab, setTab] = useState<Tab>(read);
  useEffect(() => {
    const on = () => setTab(read());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return tab;
}

const n = (x: number) => x.toLocaleString();
const files = (x: number) => `${n(x)} file${x === 1 ? "" : "s"}`;

/** A scan's result in plain words: what changed first, then what went wrong. */
export function scanWords(r: ScanResult): { text: string; tone: "ok" | "warn" } {
  const c = r.counts;
  if (!c) return { text: r.summary, tone: "ok" };
  const total = c.added + c.updated + c.unchanged;
  const said: string[] = [];
  if (c.added) said.push(`Found ${n(c.added)} new file${c.added === 1 ? "" : "s"}, now in the Library${r.scheduled ? " and on the schedule" : ""}.`);
  if (c.updated) said.push(`${files(c.updated)} had changed and ${c.updated === 1 ? "was" : "were"} read again.`);
  if (!c.added && !c.updated) said.push(`Checked all ${files(total)}. Nothing new since the last look.`);
  const warn: string[] = [];
  if (c.unreachable.length) warn.push(`Couldn't reach ${c.unreachable.join(", ")}. Is the drive plugged in?`);
  if (c.missing) warn.push(`${files(c.missing)} went missing and won't be scheduled.`);
  if (c.failed) warn.push(`${files(c.failed)} couldn't be read.`);
  return { text: [...said, ...warn].join(" "), tone: warn.length ? "warn" : "ok" };
}

type Job = "scan" | "rebuild" | "restart" | "tidy";
const WORKING: Record<Job, string> = {
  tidy: "Looking for new files, then at their names. Years are looked up on Wikipedia, which can take a minute\u2026",
  scan: "Looking for new files\u2026", rebuild: "Rebuilding the schedule\u2026", restart: "Restarting the player\u2026" };

type Plan = (TidyRename & { pick: boolean; name: string })[];

function StationActions({ onPlan }: { onPlan: (plan: Plan) => void }) {
  const { refresh } = useStation();
  const [busy, setBusy] = useState<Job | null>(null);
  const [result, setResult] = useState<{ text: string; tone: "ok" | "warn" | "error" } | null>(null);

  const run = async (job: Job, fn: () => Promise<{ text: string; tone: "ok" | "warn" }>) => {
    setBusy(job);
    setResult(null);
    try {
      setResult(await fn());
      refresh();
    } catch (e) {
      setResult({ text: (e as Error).message, tone: "error" });
    } finally {
      setBusy(null);
    }
  };

  return (
    <Panel title="Station actions">
      <div className="controls">
        <button type="button" disabled={busy !== null} onClick={() => run("scan", async () => scanWords(await api.scan()))}>
          {busy === "scan" ? "Scanning\u2026" : "Rescan library"}
        </button>
        <button type="button" disabled={busy !== null} onClick={() => confirm("Rebuild every program after the one on air now? Manual overrides are kept.")
          && run("rebuild", async () => {
            const r = await api.regenerate();
            return { text: `Schedule rebuilt: ${n(r.scheduled)} program${r.scheduled === 1 ? "" : "s"} lined up after the one on air.`, tone: "ok" };
          })}>
          {busy === "rebuild" ? "Rebuilding\u2026" : "Rebuild schedule"}
        </button>
        <button type="button" disabled={busy !== null} onClick={() => run("restart", async () => {
          await api.restartPlayer();
          return { text: "Player restarted. The picture comes back in a few seconds.", tone: "ok" };
        })}>
          {busy === "restart" ? "Restarting\u2026" : "Restart player"}
        </button>
        <button type="button" disabled={busy !== null} onClick={() => run("tidy", async () => {
          const r = await api.tidyPlan();
          onPlan(r.renames.map((x) => ({ ...x, pick: true, name: x.new })));
          return r.renames.length
            ? { text: `${files(r.renames.length)} could have tidier names. Check them below.`, tone: "ok" }
            : { text: "Every film already has a tidy name.", tone: "ok" };
        })}>
          {busy === "tidy" ? "Looking\u2026" : "Tidy file names"}
        </button>
      </div>
      <p className={`action-result ${result?.tone ?? ""}`} role="status" aria-live="polite">
        {busy ? WORKING[busy] : result?.text ?? "Rescan after adding files to the drive. Tidy renames messy film files to Title (Year). Rebuild after changing blocks. Restart if the picture freezes."}
      </p>
    </Panel>
  );
}

function TidyPanel({ plan, setPlan }: { plan: Plan; setPlan: (p: Plan | null) => void }) {
  const { refresh } = useStation();
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<{ text: string; skipped: string[]; tone: "ok" | "warn" | "error" } | null>(null);
  const picked = plan.filter((r) => r.pick && r.name.trim());
  const change = (i: number, edit: Partial<Plan[number]>) => setPlan(plan.map((r, j) => (j === i ? { ...r, ...edit } : r)));

  const rename = async () => {
    setBusy(true);
    try {
      const r = await api.tidyApply(picked.map((x) => ({ id: x.id, new: x.name.trim() })));
      setDone({ text: r.renamed.length ? `Renamed ${files(r.renamed.length)}.` : "Nothing was renamed.", skipped: r.skipped, tone: r.skipped.length ? "warn" : "ok" });
      const renamed = new Set(r.renamed.map((x) => x.id));
      setPlan(plan.filter((x) => !renamed.has(x.id)));
      refresh();
    } catch (e) {
      setDone({ text: (e as Error).message, skipped: [], tone: "error" });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Panel title="Tidy file names">
      {done && (
        <div className={`action-result tidy-done ${done.tone}`} role="status">
          {done.text}
          {done.skipped.length > 0 && <ul>{done.skipped.map((s) => <li key={s}>{s}</li>)}</ul>}
        </div>
      )}
      {plan.length > 0 && <>
        <p className="tidy-intro">
          Untick any you'd rather keep, or fix a name before renaming. Files stay in their folders, subtitles follow
          their film, and each film keeps its place in the schedule.
        </p>
        <ul className="tidy-list">
          {plan.map((r, i) => (
            <li key={r.id} className={r.pick ? "" : "off"}>
              <input type="checkbox" checked={r.pick} aria-label={`Rename ${r.old}`} onChange={(e) => change(i, { pick: e.target.checked })} />
              <div>
                <div className="tidy-old" title={`${r.folder}/${r.old}`}>{r.old}</div>
                <input type="text" value={r.name} disabled={!r.pick} aria-label={`New name for ${r.old}`} onChange={(e) => change(i, { name: e.target.value })} />
                {r.year_found && <small>Year from Wikipedia</small>}
                {r.no_year && <small className="tidy-warn">No year found. Add it in brackets if you know it</small>}
              </div>
            </li>
          ))}
        </ul>
      </>}
      <div className="controls">
        {plan.length > 0 && (
          <button type="button" className="primary" disabled={busy || !picked.length} onClick={rename}>
            {busy ? "Renaming\u2026" : `Rename ${files(picked.length)}`}
          </button>
        )}
        <button type="button" disabled={busy} onClick={() => setPlan(null)}>{plan.length ? "Cancel" : "Close"}</button>
      </div>
    </Panel>
  );
}

export function SettingsPage() {
  const tab = useTab();
  const [tidy, setTidy] = useState<Plan | null>(null);
  // Every tab stays loaded, so an unsaved change or a "rebuild now" reminder is still there after a look at another.
  const page = (id: Tab, children: ReactNode) => <div className="settings-tab" hidden={tab !== id}>{children}</div>;

  return (
    <div className="settings-page">
      <UpdatePanel />
      <nav className="settings-tabs" aria-label="Settings">
        {TABS.map((t) => <a key={t.id} href={`#/settings?tab=${t.id}`} aria-current={tab === t.id ? "page" : undefined}>{t.label}</a>)}
      </nav>
      {page("picture", <PicturePanel />)}
      {page("screen", <><SubtitlePanel /><TitleCardPanel /></>)}
      {page("night", <NightPanel />)}
      {page("station", <StationSettingsPanels />)}
      {page("system", <>
        <div className="settings-grid">
          <StationActions onPlan={setTidy} />
          <BackupPanel />
        </div>
        {tidy && <TidyPanel plan={tidy} setPlan={setTidy} />}
        <SystemInfo />
        {/* Phosphor is a dark-screen setting; the /board look keeps its own orange. */}
        {document.documentElement.dataset.theme !== "board" && <DisplayPanel />}
      </>)}
    </div>
  );
}
