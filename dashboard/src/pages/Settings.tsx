import { useEffect, useRef, useState } from "react";
import { api, type Picture, type PictureState } from "../api";
import { useStation } from "../station";
import { getPhosphor, PHOSPHORS, setPhosphor, type Phosphor } from "../phosphor";
import { Panel, Segmented } from "../ui";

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
  const isDefault = (Object.keys(state.defaults) as (keyof Picture)[]).every((k) => draft[k] === state.defaults[k]);

  return (
    <Panel title="CRT picture" aside={state.live ? "Live" : "Station offline"}>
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
        <span className="label">Sharpening</span>
        <div><Segmented label="Sharpening" value={String(draft.sharpen)} options={SHARPEN}
                        onChange={(v) => change({ sharpen: Number(v) })} /></div>
        <span className="hint">Crisper edges after the analog blur. Too much draws bright halos around outlines.</span>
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
      <div className="controls">
        <button type="button" disabled={isDefault} onClick={() => change(state.defaults)}>Reset to normal</button>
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
    if (a.sharpen_scale < 1) parts.push(`sharpening ×${a.sharpen_scale}`);
    now = `${a.title}: ${parts.join(", ")}`;
  }
  return <p className={`auto-status mono small ${on ? "" : "off"}`}>{on ? "Now" : "Would apply"} — {now}{progress}</p>;
}

const LABELS: Record<string, string> = {
  station: "Station", library: "Media library", schedule: "Scheduling rules", playout: "Playback & output",
  web: "Network", storage: "Storage",
};

function fmt(v: unknown): string {
  if (Array.isArray(v)) return v.join("\n") || "—";
  if (typeof v === "boolean") return v ? "Yes" : "No";
  if (v === null || v === undefined || v === "") return "—";
  return String(v);
}

export function SettingsPage() {
  const { act } = useStation();
  const [settings, setSettings] = useState<Record<string, Record<string, unknown> | string> | null>(null);
  useEffect(() => { api.settings().then(setSettings); }, []);

  return (
    <div className="settings-page">
      <Panel num="00" title="Station actions">
        <div className="controls">
          <button type="button" onClick={() => act("Library scan", api.scan, (r) => r.summary)}>Rescan library</button>
          <button type="button" onClick={() => confirm("Rebuild every program after the one on air now? Manual overrides are kept.")
            && act("Schedule rebuild", api.regenerate, (r) => `${r.scheduled} entries`)}>Rebuild schedule</button>
          <button type="button" onClick={() => act("Player restart", api.restartPlayer)}>Restart player</button>
        </div>
        <p className="dim small">
          The CRT picture settings below change the feed live. Everything else is read-only here: edit
          <span className="mono"> config/station.toml</span> and restart the station.
        </p>
      </Panel>
      <PicturePanel />
      {/* Phosphor is a dark-screen setting; the /board look keeps its own orange. */}
      {document.documentElement.dataset.theme !== "board" && <DisplayPanel />}
      <div className="settings-grid">
        {settings && Object.entries(settings).filter(([, v]) => typeof v === "object").map(([section, values], i) => (
          <Panel key={section} num={String(i + 1).padStart(2, "0")} title={LABELS[section] ?? section}>
            <dl className="kv">
              {Object.entries(values as Record<string, unknown>).map(([k, v]) => (
                <div key={k} className="kv-row">
                  <dt>{k.replace(/_/g, " ")}</dt>
                  <dd className="mono">{k === "db_bytes" ? `${((v as number) / 1e6).toFixed(1)} MB` : fmt(v)}</dd>
                </div>
              ))}
            </dl>
          </Panel>
        ))}
      </div>
      {settings && <p className="dim small mono">Software version {String(settings.version)}</p>}
    </div>
  );
}
