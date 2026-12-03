// The Jellyfin part of the Media library drawer: connect a server, then choose which of its libraries to use.
// The API key is sent once, when connecting; the station never sends it back (see station/library/jellyfin.py).
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, type Duplicates, type JellyfinLibrary, type JellyfinState } from "../api";
import { useStation } from "../station";
import { Drawer, Field } from "../ui";

/** The connection as the station sees it, kept current so a server that goes down shows here. */
export function useJellyfin(): [JellyfinState | null, (s: JellyfinState) => void] {
  const [state, setState] = useState<JellyfinState | null>(null);
  const refresh = useCallback(() => { api.jellyfin().then(setState, () => undefined); }, []);
  useEffect(() => {
    refresh();
    const id = window.setInterval(refresh, 30000);
    return () => window.clearInterval(id);
  }, [refresh]);
  return [state, setState];
}

/** One line for the Media library card. */
export function jellyfinSummary(s: JellyfinState | null): string {
  if (!s) return "…";
  if (!s.connected) return "Not connected";
  if (s.libraries.length === 0) return `${s.server_name}: no libraries chosen yet`;
  return `${s.server_name}: ${s.libraries.map((l) => l.name).join(", ")} (${s.titles.toLocaleString()} titles)`;
}

/** Address and key. Takes over the drawer, then hands back to the Media library. */
export function ConnectJellyfin({ url: current, onConnected, onClose }: { url: string; onConnected: (s: JellyfinState) => void; onClose: () => void }) {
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
            footer={<>
              <button type="submit" form="jellyfin-form" className="primary" disabled={busy || !url.trim() || !key.trim()}>{busy ? "Connecting…" : "Connect"}</button>
              <button type="button" onClick={onClose}>Back</button>
            </>}>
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

/** The section inside the Media library drawer. `chosen` null means "as saved"; the drawer's Save button saves it. */
export function JellyfinSection({ state, chosen, duplicates, onDuplicates, onChoose, onState, onConnect }: {
  state: JellyfinState | null; chosen: string[] | null; onChoose: (ids: string[]) => void;
  duplicates: Duplicates; onDuplicates: (d: Duplicates) => void;
  onState: (s: JellyfinState) => void; onConnect: () => void;
}) {
  const { act } = useStation();
  const [found, setFound] = useState<JellyfinLibrary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const url = state?.connected ? state.url : null;
  const none = state?.connected === true && state.libraries.length === 0;
  useEffect(() => {
    setFound(null);
    setError(null);
    if (!url) return;
    let current = true;
    api.jellyfinLibraries().then((l) => {
      if (!current) return;
      setFound(l);
      if (none && chosen === null) onChoose(l.map((x) => x.id));   // just connected: start with everything ticked
    }, (e) => current && setError((e as Error).message));
    return () => { current = false; };
  }, [url]);

  const disconnect = async () => {
    if (!state?.connected || !confirm(`Disconnect ${state.server_name}? Its titles go off air. Their history, tags and notes are kept in case you reconnect.`)) return;
    const s = await act("Jellyfin", api.disconnectJellyfin, () => "disconnected");
    if (s) onState(s);
  };
  const picked = chosen ?? (state?.connected ? state.libraries.map((l) => l.id) : []);

  return (
    <section className="drawer-section" data-setting="jellyfin" tabIndex={-1} aria-label="Jellyfin">
      <h3>Jellyfin</h3>
      {!state ? <p className="dim small">Loading…</p> : !state.connected ? (
        <>
          <p className="dim small">Already have a Jellyfin server? The station can play its movies and episodes over your network, with nothing to copy.</p>
          <div><button type="button" onClick={onConnect}>Connect Jellyfin</button></div>
        </>
      ) : (
        <>
          <p className="small">Connected to {state.server_name} <span className="mono dim">{state.url}</span></p>
          <div className="field">
            <span className="label">Libraries to play from</span>
            {error ? <p className="folder-error small" role="alert">{error}</p> : !found ? <p className="dim small">Asking {state.server_name}…</p>
              : found.length === 0 ? <p className="dim small">{state.server_name} has no movie or TV libraries yet.</p> : (
              <ul className="check-list">
                {found.map((l) => (
                  <li key={l.id}><label>
                    <input type="checkbox" checked={picked.includes(l.id)}
                           onChange={(e) => onChoose(e.target.checked ? [...picked, l.id] : picked.filter((x) => x !== l.id))} />
                    <span>{l.name}</span>
                  </label></li>
                ))}
              </ul>
            )}
            <span className="hint">
              Keep ads and station IDs in the folders above. They also fill in, with any local programs, whenever Jellyfin can't be reached.
            </span>
          </div>
          <Field label="When a title is in Jellyfin and in your folders"
                 hint={<>
                   {state.duplicates > 0 ? `${state.duplicates.toLocaleString()} title${state.duplicates === 1 ? " is" : "s are"} in both now. ` : "None are in both now. "}
                   {duplicates === "both" ? "Each copy counts as its own title, so these come round about twice as often."
                     : duplicates === "jellyfin" ? "If Jellyfin can't be reached, your own copy takes over. Auto picture and bar trimming only work on your own copies."
                     : "Jellyfin is only used for titles you don't have in your folders."}
                 </>}>
            <select name="duplicates" value={duplicates} onChange={(e) => onDuplicates(e.target.value as Duplicates)}>
              <option value="jellyfin">Play Jellyfin's copy</option>
              <option value="station">Play the copy in your folders</option>
              <option value="both">Treat them as two titles</option>
            </select>
          </Field>
          <div className="controls">
            <button type="button" onClick={onConnect}>Change server or key</button>
            <button type="button" className="danger" onClick={disconnect}>Disconnect</button>
          </div>
        </>
      )}
    </section>
  );
}
