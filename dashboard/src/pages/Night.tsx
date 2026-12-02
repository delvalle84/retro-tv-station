// Going off the air at night: the hours, and what the TV shows until morning.
import { useEffect, useState } from "react";
import { api, type NightPattern, type NightShow, type Picture, type PictureState, type StationSettings } from "../api";
import { minToTime, timeToMin } from "../format";
import { useStation } from "../station";
import { Panel, Segmented } from "../ui";
import electronic from "../titlecards/night_electronic.webp";
import monoscope from "../titlecards/night_monoscope.webp";
import transmitter from "../titlecards/night_transmitter.webp";

const PATTERNS: { value: NightPattern; label: string; image: string }[] = [
  { value: "transmitter", label: "Transmitter", image: transmitter },
  { value: "monoscope", label: "1950s monoscope", image: monoscope },
  { value: "electronic", label: "1970s electronic", image: electronic },
];
const SHOWS: { value: NightShow; label: string }[] = [
  { value: "pattern_dark", label: "Test pattern, then dark" }, { value: "pattern", label: "Test pattern all night" },
  { value: "static", label: "Static" }, { value: "dark", label: "Dark screen" },
];
const HOURS = ["sign_off_min", "sign_off_weekend_min", "sign_on_min"] as const;
type Hours = Pick<StationSettings["schedule"], "sign_off" | (typeof HOURS)[number]>;

export function NightPanel() {
  const { act } = useStation();
  const [state, setState] = useState<PictureState | null>(null);
  const [saved, setSaved] = useState<Hours | null>(null);
  const [draft, setDraft] = useState<Hours | null>(null);
  const [busy, setBusy] = useState(false);
  const take = (s: StationSettings) => {
    const { sign_off, sign_off_min, sign_off_weekend_min, sign_on_min } = s.schedule;
    const h = { sign_off, sign_off_min, sign_off_weekend_min, sign_on_min };
    setSaved(h); setDraft(h);
  };
  useEffect(() => { api.picture().then(setState, () => undefined); api.settings().then(take, () => undefined); }, []);
  if (!state || !saved || !draft) return null;

  const look = async (update: Partial<Picture>) => {
    const s = await act("Off the air", () => api.setPicture(update), () => "saved");
    if (s) setState(s);
  };
  const { night_show: show, night_pattern: pattern, night_sound: sound } = state.settings;
  const dirty = (Object.keys(saved) as (keyof Hours)[]).some((k) => draft[k] !== saved[k]);
  const clash = draft.sign_off && (draft.sign_off_min === draft.sign_on_min || draft.sign_off_weekend_min === draft.sign_on_min);
  // The hours only mean something once the schedule follows them, so saving does both.
  const save = async () => {
    setBusy(true);
    const ok = await act("Off the air", async () => {
      take(await api.saveSettings({ schedule: draft }));
      return api.regenerate();
    }, () => "saved, and the schedule follows it");
    if (!ok) api.settings().then(take, () => undefined);
    setBusy(false);
  };
  const time = (key: (typeof HOURS)[number], label: string) => (
    <label className="field">
      <span className="label">{label}</span>
      <input type="time" required value={minToTime(draft[key])}
             onChange={(e) => e.target.value && setDraft({ ...draft, [key]: timeToMin(e.target.value) })} />
    </label>
  );
  return (
    <Panel title="Off the air at night">
      <div className="field">
        <span className="label">Sign off at night</span>
        <div><Segmented label="Sign off at night" value={draft.sign_off ? "on" : "off"} options={[{ value: "off", label: "Off" }, { value: "on", label: "On" }]}
                        onChange={(v) => setDraft({ ...draft, sign_off: v === "on" })} /></div>
        <span className="hint">Stations used to say good night and stop until morning. The last program always finishes first, even if it runs past the time.</span>
      </div>
      {draft.sign_off && (
        <>
          <div className="night-hours">
            {time("sign_off_min", "Sign off")}
            {time("sign_off_weekend_min", "Fri and Sat nights")}
            {time("sign_on_min", "Sign on")}
          </div>
          {clash && <p className="folder-error small">Sign off and sign on can't be the same time.</p>}
        </>
      )}
      {dirty && (
        <div className="field">
          <div className="controls"><button type="button" className="primary" disabled={busy || clash} onClick={save}>{busy ? "Saving…" : "Save and update the schedule"}</button></div>
          <span className="hint">Programs after the one that's on now are picked again. Anything you scheduled yourself stays, also at night.</span>
        </div>
      )}
      {draft.sign_off && (
        <>
          <label className="field">
            <span className="label">Until morning, show</span>
            <select value={show} onChange={(e) => look({ night_show: e.target.value as NightShow })}>
              {SHOWS.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
            </select>
            <span className="hint">{show === "pattern_dark" ? "The screen goes dark after half an hour, which is kindest to an old tube."
              : show === "pattern" ? "It moves slowly and dims after half an hour, but a still picture every night can still mark an old tube."
              : show === "static" ? "Snow, like a channel with nothing on it." : "Only the good night and good morning cards are shown."}</span>
          </label>
          {show.startsWith("pattern") && (
            <div className="field">
              <span className="label" id="night-pattern">Test pattern</span>
              <div className="card-styles" role="radiogroup" aria-labelledby="night-pattern">
                {PATTERNS.map((p) => (
                  <button key={p.value} type="button" role="radio" aria-checked={pattern === p.value} className={pattern === p.value ? "on" : ""}
                          onClick={() => pattern !== p.value && look({ night_pattern: p.value })}>
                    <img src={p.image} alt="" width={480} height={360} loading="lazy" />
                    <span>{p.label}</span>
                  </button>
                ))}
              </div>
              <span className="hint">Drawn with your own station's name. The good night card uses the style chosen under On-screen cards.</span>
            </div>
          )}
          {show !== "dark" && (
            <div className="field">
              <span className="label">Sound</span>
              <div><Segmented label="Sound while off the air" value={sound ? "on" : "off"} options={[{ value: "off", label: "Silent" }, { value: "on", label: show === "static" ? "Quiet hiss" : "Quiet tone" }]}
                              onChange={(v) => look({ night_sound: v === "on" })} /></div>
            </div>
          )}
          <div className="controls">
            <button type="button" onClick={() => act("Good night card", () => api.showNight("goodnight"), () => "on the TV now")}>Show good night now</button>
            <button type="button" onClick={() => act("Test pattern", () => api.showNight("pattern"), () => "on the TV now")}>Show test pattern now</button>
          </div>
          <p className="dim small">Have an old sign-off film? Put it in a folder named <span className="mono">signoff</span> in your library and it plays instead of the good night card. One in <span className="mono">signon</span> opens the day.</p>
        </>
      )}
    </Panel>
  );
}
