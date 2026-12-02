// Software updates: shown at the top of Settings only when there's something to do or say.
// "Check for updates" lives in System info.
import { useEffect, useState } from "react";
import { api, type UpdateState } from "../api";
import { useStation } from "../station";
import { Panel } from "../ui";

const CHANGED = "uhf13-updates-changed";   // System info's check button tells the panel to look again

export function UpdatePanel() {
  const { act } = useStation();
  const [state, setState] = useState<UpdateState | null>(null);
  const [installing, setInstalling] = useState<{ to: string; from: string } | null>(null);
  const [away, setAway] = useState(false);

  useEffect(() => {
    const load = () => api.updates().then((s) => {
      setState(s);
      if (s.step && s.available) setInstalling({ to: s.available, from: s.version });   // started from another device
    }, () => undefined);
    load();
    window.addEventListener(CHANGED, load);
    return () => window.removeEventListener(CHANGED, load);
  }, []);

  useEffect(() => {
    if (!installing) return;
    const id = window.setInterval(async () => {
      try {
        const s = await api.updates();
        setAway(false);
        setState(s);
        // This page belongs to the old version, so it has to be loaded again.
        if (s.version !== installing.from) window.location.reload();
        else if (!s.step) setInstalling(null);
      } catch { setAway(true); }
    }, 2000);
    return () => window.clearInterval(id);
  }, [installing]);

  if (!state) return null;
  const { last } = state;
  const wentBack = last?.state === "failed" && last.from === state.version;

  if (installing) {
    return (
      <Panel title="Software update" className="update-panel">
        <p role="status">{away ? "Restarting" : state.step ?? "Starting"}…</p>
        <p className="dim small">Installing version {installing.to}. This can take several minutes. The station stays on the air until it restarts at the end.</p>
      </Panel>
    );
  }
  if (!state.available && !wentBack) return null;

  const install = async () => {
    if (!confirm(`Install version ${state.available}? The TV goes dark for about 20 seconds at the end, then picks up where the schedule says.`)) return;
    const s = await act("Update", () => api.installUpdate(state.available!), () => "started");
    if (s) { setState(s); setInstalling({ to: state.available!, from: state.version }); }
  };
  return (
    <Panel title="Software update" aside={`You have ${state.version}`} className="update-panel">
      {state.available && <p><strong>Version {state.available} is available.</strong></p>}
      {state.notes && <div className="update-notes">{state.notes}</div>}
      {state.install_error && <p className="folder-error" role="alert">{state.install_error}</p>}
      {wentBack && !state.install_error && (
        <p className="folder-error">Version {last.to} was installed but didn't start properly, so the station went back to {last.from}.</p>
      )}
      {!state.available ? null : state.blocked ? <p className="dim">{state.blocked}</p> : (
        <div className="controls">
          <button type="button" className="primary" onClick={install}>{state.install_error || (wentBack && last.to === state.available) ? "Try again" : "Update now"}</button>
        </div>
      )}
    </Panel>
  );
}

export function CheckForUpdates() {
  const { toast, refresh } = useStation();
  const [busy, setBusy] = useState(false);
  const check = async () => {
    setBusy(true);
    try {
      const s = await api.checkForUpdates();
      if (s.error) toast(s.error, "error");
      else toast(s.available ? `Version ${s.available} is available` : "You have the latest version");
      window.dispatchEvent(new Event(CHANGED));
      refresh();
    } catch (e) { toast((e as Error).message, "error"); }
    setBusy(false);
  };
  return <button type="button" className="small" disabled={busy} onClick={check}>{busy ? "Checking…" : "Check for updates"}</button>;
}
