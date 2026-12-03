// Getting started: shown on a new station's home page until it's put away (see station/welcome.py).
// Films are the only step the station needs; everything else can wait.
import { useState, type ReactNode } from "react";
import { api } from "../api";
import { useStation } from "../station";
import { useAi } from "./Ai";
import { SetupDrawer, type Section } from "./StationSettings";

export function Welcome() {
  const { status, act, refresh } = useStation();
  const [ai, setAi] = useAi();
  const [open, setOpen] = useState<Section | null>(null);
  if (!status?.welcome) return null;
  const { scan, welcome } = status;
  const { program = 0, commercial = 0, bumper = 0 } = status.library.counts;
  const ticked = (s: string) => welcome.done.includes(s);
  const look = () => act("Looking for files", api.startScan, () => "started");
  const put = async (change: { done?: string; open?: false }) => { await api.welcome(change).catch(() => undefined); refresh(); };

  const films = program > 0
    ? `${program.toLocaleString()} program${program === 1 ? "" : "s"} in the library${scan.running ? ", and still looking" : ""}.`
    : scan.running ? `Looking through your folders. ${scan.read.toLocaleString()} file${scan.read === 1 ? "" : "s"} read so far. The station goes on the air by itself once there's enough to show.`
    : scan.error ?? (scan.finished ? "No films found yet. Choose the folder they're in, or connect Jellyfin." : "Choose the folder they're in, or connect Jellyfin.");

  const steps: { id: string; title: string; done: boolean; optional?: boolean; text: ReactNode; actions: ReactNode }[] = [
    { id: "films", title: "Add your films and shows", done: program > 0, text: <span role="status">{films}</span>,
      actions: <>
        <button type="button" className={program ? "" : "primary"} onClick={() => setOpen("library")}>{program ? "Change folders" : "Choose a folder"}</button>
        {program === 0 && !scan.running && <button type="button" onClick={look}>Look again</button>}
      </> },
    { id: "name", title: "Name your station", done: ticked("name"), text: `It's ${status.station.name}, channel ${status.station.channel}, for now. The name shows on screen and here.`,
      actions: <button type="button" onClick={() => setOpen("station")}>Change the name</button> },
    { id: "picture", title: "Adjust the picture", done: ticked("picture"),
      text: "Do this while you watch the TV. An old set often needs a screen edge margin and a lower white limit.",
      actions: <button type="button" onClick={() => { put({ done: "picture" }); window.location.hash = "#/settings?show=picture"; }}>Picture settings</button> },
    { id: "ads", title: "Add old commercials and station IDs", done: commercial + bumper > 0, optional: true,
      text: commercial + bumper > 0 ? `${commercial.toLocaleString()} commercial${commercial === 1 ? "" : "s"} and ${bumper.toLocaleString()} station ID${bumper === 1 ? "" : "s"}.`
        : <>They fill the breaks between programs. Put them in folders named <span className="mono">commercials</span> and <span className="mono">bumpers</span> inside one of your library folders.</>,
      actions: commercial + bumper === 0 && program > 0 && <button type="button" disabled={scan.running} onClick={look}>{scan.running ? "Looking…" : "Look for new files"}</button> },
    { id: "ai", title: "Connect an AI director", done: !!ai?.connected, optional: true,
      text: ai?.connected ? `Connected to ${ai.name}.` : "Ask for programming in plain words, and get a description for every title. It needs an API key, which costs a little to use.",
      actions: ai?.enabled && !ai.connected && <button type="button" onClick={() => setOpen("ai")}>Connect an AI</button> },
  ];
  const left = steps.filter((s) => !s.done && !s.optional).length;

  return (
    <section className="welcome" aria-labelledby="welcome-title">
      <div className="welcome-head">
        <div>
          <h1 id="welcome-title">{left === 0 ? "Your station is set up." : "Let's get you on the air."}</h1>
          <p>{left === 0 ? "Anything left here can wait, and it's all in Settings too." : "The station only needs films to start. The rest can wait."}</p>
        </div>
        {program > 0 && <button type="button" className={left === 0 ? "primary" : ""} onClick={() => put({ open: false })}>{left === 0 ? "Done" : "Hide this"}</button>}
      </div>
      <ol>
        {steps.map((s, i) => (
          <li key={s.id} className={s.done ? "is-done" : ""}>
            <span className="welcome-mark" aria-hidden="true">{s.done ? "✓" : i + 1}</span>
            <div className="welcome-step">
              <h2>{s.title}{s.optional && !s.done && <span className="welcome-optional">Optional</span>}{s.done && <span className="bb-sr"> (done)</span>}</h2>
              <p>{s.text}</p>
            </div>
            <div className="welcome-actions">{s.actions}</div>
          </li>
        ))}
      </ol>
      {open && <SetupDrawer section={open} ai={ai} onClose={() => setOpen(null)} onAi={setAi} onSaved={(section) => {
        setOpen(null);
        if (section === "station") put({ done: "name" });
        else if (section === "library") look();
        else refresh();
      }} />}
    </section>
  );
}
