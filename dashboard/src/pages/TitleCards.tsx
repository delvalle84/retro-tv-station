// Title cards as programs start, and the full-screen coming-up card during breaks.
import { useEffect, useState } from "react";
import { api, type Picture, type PictureState, type TitleCardStyle } from "../api";
import { useStation } from "../station";
import { Panel, Segmented } from "../ui";
import feature from "../titlecards/feature.webp";
import listing from "../titlecards/listing.webp";
import lowerThird from "../titlecards/lower_third.webp";
import pattern from "../titlecards/pattern.webp";

// The samples are the station's own cards over a frame of Night of the Living Dead (1968), which is in the public domain.
const STYLES: { value: TitleCardStyle; label: string; image: string }[] = [
  { value: "feature", label: "Feature presentation", image: feature },
  { value: "lower_third", label: "Lower third", image: lowerThird },
  { value: "listing", label: "TV listing", image: listing },
  { value: "pattern", label: "Test pattern", image: pattern },
];

export function TitleCardPanel() {
  const { act } = useStation();
  const [state, setState] = useState<PictureState | null>(null);
  useEffect(() => { api.picture().then(setState, () => undefined); }, []);
  if (!state) return null;
  const { title_card: on, title_card_style: style, coming_up: board } = state.settings;
  const change = async (update: Partial<Picture>) => {
    const s = await act("Title cards", () => api.setPicture(update), () => "saved");
    if (s) setState(s);
  };
  return (
    <Panel title="On-screen cards">
      <div className="field-grid">
        <div className="field">
          <span className="label">Show title cards on the TV</span>
          <div><Segmented label="Show title cards on the TV" value={on ? "on" : "off"} options={[{ value: "off", label: "Off" }, { value: "on", label: "On" }]}
                          onChange={(v) => change({ title_card: v === "on" })} /></div>
          <span className="hint">What's on and what's next, over the bottom of the picture for a few seconds as each program starts.</span>
        </div>
        <div className="field">
          <span className="label">Show what's coming up during breaks</span>
          <div><Segmented label="Show what's coming up during breaks" value={String(board)}
                          options={[{ value: "0", label: "Off" }, { value: "1", label: "Most breaks" }, { value: "2", label: "Every break" }]}
                          onChange={(v) => change({ coming_up: Number(v) })} /></div>
          <span className="hint">
            A full screen of the next few programs, in the gap most breaks have just before the station ID. Off shows “Please stand by” there,
            as before. Most breaks still gives “Please stand by” its turn, about one time in four.
          </span>
        </div>
      </div>
      <div className="field">
        <span className="label" id="card-style">Style</span>
        <div className="card-styles" role="radiogroup" aria-labelledby="card-style">
          {STYLES.map((s) => (
            <button key={s.value} type="button" role="radio" aria-checked={style === s.value} className={style === s.value ? "on" : ""}
                    onClick={() => style !== s.value && change({ title_card_style: s.value })}>
              <img src={s.image} alt="" width={480} height={360} loading="lazy" />
              <span>{s.label}</span>
            </button>
          ))}
        </div>
        {style === "listing" && <span className="hint">This one has a large light area. If the TV's sound buzzes while it's up, lower White limit under Picture.</span>}
      </div>
      <div className="controls">
        <button type="button" onClick={() => act("Title card", () => api.showTitleCard(false), () => "on the TV now")}>Show title card now</button>
        <button type="button" onClick={() => act("Coming up", () => api.showTitleCard(true), () => "on the TV now")}>Show coming up now</button>
      </div>
    </Panel>
  );
}
