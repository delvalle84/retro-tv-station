// How film subtitles look on the TV.
import { useEffect, useRef, useState } from "react";
import { api, type Picture, type PictureState, type SubtitleStyle } from "../api";
import { useStation } from "../station";
import { Panel } from "../ui";
import band from "../titlecards/subs_band.webp";
import film from "../titlecards/subs_film.webp";
import outline from "../titlecards/subs_outline.webp";
import shadow from "../titlecards/subs_shadow.webp";

// Drawn by the player itself, over a frame of Night of the Living Dead (1968), which is in the public domain.
const STYLES: { value: SubtitleStyle; label: string; image: string }[] = [
  { value: "outline", label: "Outline", image: outline },
  { value: "shadow", label: "Drop shadow", image: shadow },
  { value: "film", label: "Film print", image: film },
  { value: "band", label: "Dark band", image: band },
];

type Subtitles = Pick<Picture, "subtitle_style" | "subtitle_size" | "subtitle_height">;
const only = ({ subtitle_style, subtitle_size, subtitle_height }: Picture): Subtitles => ({ subtitle_style, subtitle_size, subtitle_height });

export function SubtitlePanel() {
  const { act } = useStation();
  const [state, setState] = useState<PictureState | null>(null);
  const [draft, setDraft] = useState<Subtitles | null>(null);
  const timer = useRef<number>();
  const pending = useRef<Partial<Subtitles>>({});
  useEffect(() => { api.picture().then((s) => { setState(s); setDraft(only(s.settings)); }, () => undefined); }, []);
  if (!state || !draft) return null;

  const send = async () => {
    const update = pending.current;
    pending.current = {};
    const s = await act("Subtitles", () => api.setPicture(update), () => "saved");
    if (s) { setState(s); setDraft({ ...only(s.settings), ...pending.current }); }
  };
  const change = (update: Partial<Subtitles>, delay = 0) => {
    setDraft({ ...draft, ...update });
    pending.current = { ...pending.current, ...update };
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(send, delay);   // sliders: send once dragging pauses
  };
  const defaults = only(state.defaults);
  const isDefault = (Object.keys(defaults) as (keyof Subtitles)[]).every((k) => draft[k] === defaults[k]);

  return (
    <Panel title="Subtitles" aside={state.live ? "Live" : "Station offline"}>
      <div className="field">
        <span className="label" id="subtitle-style">Style</span>
        <div className="card-styles" role="radiogroup" aria-labelledby="subtitle-style">
          {STYLES.map((s) => (
            <button key={s.value} type="button" role="radio" aria-checked={draft.subtitle_style === s.value} className={draft.subtitle_style === s.value ? "on" : ""}
                    onClick={() => draft.subtitle_style !== s.value && change({ subtitle_style: s.value })}>
              <img src={s.image} alt="" width={480} height={360} loading="lazy" />
              <span>{s.label}</span>
            </button>
          ))}
        </div>
      </div>
      <div className="field-grid">
        <div className="field">
          <label className="label" htmlFor="sub-size">Size<span className="mono slider-value">{draft.subtitle_size}%</span></label>
          <input id="sub-size" type="range" min={70} max={160} step={5} value={draft.subtitle_size}
                 onChange={(e) => change({ subtitle_size: Number(e.target.value) }, 200)} />
          <span className="hint">Larger is easier to read on a soft picture. Lines that get too long wrap onto another line.</span>
        </div>
        <div className="field">
          <label className="label" htmlFor="sub-height">Height<span className="mono slider-value">{draft.subtitle_height}%</span></label>
          <input id="sub-height" type="range" min={0} max={40} step={1} value={draft.subtitle_height}
                 onChange={(e) => change({ subtitle_height: Number(e.target.value) }, 200)} />
          <span className="hint">How far up from the bottom. Raise it if the edge of the screen cuts them off.</span>
        </div>
      </div>
      <div className="controls">
        <button type="button" onClick={() => act("Subtitles", () => api.showSubtitles(), () => "a sample is on the TV now")}>Show a sample now</button>
        <button type="button" disabled={isDefault} onClick={() => change(defaults)}>Reset to normal</button>
      </div>
      <p className="dim small">
        The sample stays up for 12 seconds and follows your changes. Subtitles that are part of the film's picture can't be changed, and some files bring a style of their own.
      </p>
    </Panel>
  );
}
