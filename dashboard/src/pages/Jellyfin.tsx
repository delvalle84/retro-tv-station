// Jellyfin on the Settings page: connect a server, then choose which of its libraries the station may use.
// The API key is sent once, when connecting; the station never sends it back (see station/library/jellyfin.py).
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, type JellyfinLibrary, type JellyfinState } from "../api";
import { useStation } from "../station";
import { Drawer, Field, Panel } from "../ui";

export function JellyfinCard() {
  const { act } = useStation();
  const [state, setState] = useState<JellyfinState | null>(null);
  const [open, setOpen] = useState(false);
  const [rebuild, setRebuild] = useState(false);   // new titles only reach the schedule when it's next built
  const refresh = useCallback(() => { api.jellyfin().then(setState, () => undefined); }, []);
  useEffect(() => {
    refresh();
    const id = window.setInterval(refresh, 30000);
    return () => window.clearInterval(id);
  }, [refresh]);
  const close = useCallback(() => setOpen(false), []);
  if (!state) return null;

  return (
    <>
      <Panel title="Jellyfin" aside={<button type="button" className="small" aria-label={state.connected ? "Edit Jellyfin" : "Connect Jellyfin"}
                                             onClick={() => setOpen(true)}>{state.connected ? "Edit" : "Connect"}</button>}>
        {state.connected ? (
          <div className="setting-rows">
            <button type="button" className="setting-row" onClick={() => setOpen(true)}>
              <span className="setting-label">Server</span>
              <span className="setting-value">{state.server_name}</span>
              {state.error && <span className="folder-error small">{state.error} Its programs stay on the schedule; local files fill in until it's back.</span>}
            </button>
            <button type="button" className="setting-row" onClick={() => setOpen(true)}>
              <span className="setting-label">Libraries</span>
              <span className="setting-value">{state.libraries.map((l) => l.name).join(", ") || "None chosen yet"}</span>
            </button>
            <button type="button" className="setting-row" onClick={() => setOpen(true)}>
              <span className="setting-label">Titles available</span>
              <span className="setting-value">{state.titles.toLocaleString()}</span>
            </button>
          </div>
        ) : (
          <p className="dim small">Already have a Jellyfin server? The station can play its movies and episodes over your network, with nothing to copy.</p>
        )}
        {rebuild && state.connected && (
          <div className="setting-next">
            <p className="small">Saved. Rebuild the schedule to start using the change now.</p>
            <button type="button" className="attention" onClick={async () => {
              if (!confirm("Rebuild every program after the one on air now? Manual overrides are kept.")) return;
              if (await act("Schedule rebuild", api.regenerate, (r) => `${r.scheduled} entries`)) setRebuild(false);
            }}>Rebuild schedule now</button>
          </div>
        )}
      </Panel>
      {open && <JellyfinDrawer state={state} onState={setState} onClose={close}
                               onSaved={() => { setRebuild(true); close(); }} />}
    </>
  );
}

function JellyfinDrawer({ state, onState, onSaved, onClose }: {
  state: JellyfinState; onState: (s: JellyfinState) => void; onSaved: () => void; onClose: () => void;
}) {
  const [changing, setChanging] = useState(false);
  return state.connected && !changing
    ? <Libraries state={state} onState={onState} onSaved={onSaved} onClose={onClose} onChangeServer={() => setChanging(true)} />
    : <Connect url={state.connected ? state.url : ""} onClose={onClose} onConnected={(s) => { onState(s); setChanging(false); }} />;
}

/** Step 1: address and key. */
function Connect({ url: current, onConnected, onClose }: { url: string; onConnected: (s: JellyfinState) => void; onClose: () => void }) {
  const { act } = useStation();
  const [url, setUrl] = useState(current);
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    const s = await act("Jellyfin", () => api.connectJellyfin(url, key), () => "connected");
    setBusy(false);
    if (s) onConnected(s);
  };
  return (
    <Drawer title="Connect Jellyfin" onClose={onClose}
            footer={<button type="submit" form="jellyfin-form" className="primary" disabled={busy || !url.trim() || !key.trim()}>
              {busy ? "Connecting…" : "Connect"}</button>}>
      <form id="jellyfin-form" onSubmit={submit}>
        <Field label="Server address" hint="What you open in a browser to use Jellyfin. If it runs on another computer, use that computer's address, not localhost.">
          <input value={url} required placeholder="192.168.1.20:8096" inputMode="url" autoCapitalize="off" autoCorrect="off" spellCheck={false}
                 onChange={(e) => setUrl(e.target.value)} />
        </Field>
        <Field label="API key" hint="In Jellyfin, open Dashboard, then API Keys, and add one named after your station. It's stored on the station and never shown again.">
          <input type="password" value={key} required autoComplete="off" onChange={(e) => setKey(e.target.value)} />
        </Field>
      </form>
    </Drawer>
  );
}

/** Step 2: which libraries. Also where the connection is changed or removed. */
function Libraries({ state, onState, onSaved, onClose, onChangeServer }: {
  state: JellyfinState & { connected: true }; onState: (s: JellyfinState) => void; onSaved: () => void; onClose: () => void; onChangeServer: () => void;
}) {
  const { act } = useStation();
  const [found, setFound] = useState<JellyfinLibrary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const before = state.libraries.map((l) => l.id);
  const [chosen, setChosen] = useState<string[]>(before);
  const [busy, setBusy] = useState(false);
  useEffect(() => { api.jellyfinLibraries().then(setFound, (e) => setError((e as Error).message)); }, []);
  const changed = chosen.length !== before.length || chosen.some((id) => !before.includes(id));
  const save = async () => {
    setBusy(true);
    const r = await act("Jellyfin", () => api.setJellyfinLibraries(chosen), (x) => x.summary);
    setBusy(false);
    if (r) { onState(r.state); onSaved(); }
  };
  const disconnect = async () => {
    if (!confirm(`Disconnect ${state.server_name}? Its titles go off air. Their history, tags and notes are kept in case you reconnect.`)) return;
    const s = await act("Jellyfin", api.disconnectJellyfin, () => "disconnected");
    if (s) { onState(s); onClose(); }
  };
  return (
    <Drawer title="Jellyfin" onClose={onClose}
            footer={<button type="button" className="primary" disabled={!changed || busy || !found} onClick={save}>
              {busy ? "Getting titles…" : "Save"}</button>}>
      <div className="field">
        <span className="label">Libraries to play from</span>
        {error ? <p className="folder-error small" role="alert">{error}</p> : !found ? <p className="dim small">Asking {state.server_name}…</p>
          : found.length === 0 ? <p className="dim small">{state.server_name} has no movie or TV libraries yet.</p> : (
          <ul className="check-list">
            {found.map((l) => (
              <li key={l.id}><label>
                <input type="checkbox" checked={chosen.includes(l.id)}
                       onChange={(e) => setChosen(e.target.checked ? [...chosen, l.id] : chosen.filter((x) => x !== l.id))} />
                <span>{l.name}</span>
              </label></li>
            ))}
          </ul>
        )}
        <span className="hint">
          Their movies and episodes join your library and stream when they're on. Keep ads and station IDs on the station itself;
          they also fill in, with any local programs, whenever Jellyfin can't be reached.
        </span>
      </div>
      <div className="field">
        <span className="label">Connection</span>
        <span className="mono folder-at">{state.url}</span>
        <div className="controls">
          <button type="button" onClick={onChangeServer}>Change server or key</button>
          <button type="button" className="danger" onClick={disconnect}>Disconnect</button>
        </div>
      </div>
    </Drawer>
  );
}
