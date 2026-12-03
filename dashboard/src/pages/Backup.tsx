// Backups: download one file with everything set up on the station, and put one back.
import { useCallback, useEffect, useRef, useState, type ChangeEvent } from "react";
import { api, type BackupState, type BackupSummary } from "../api";
import { useStation } from "../station";
import { Drawer, Panel } from "../ui";

const when = (ts: number) => new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const n = (count: number, one: string) => `${count.toLocaleString()} ${one}${count === 1 ? "" : "s"}`;
const RECENT_S = 7 * 86400;

export function BackupPanel() {
  const { toast } = useStation();
  const [state, setState] = useState<BackupState | null>(null);
  const [open, setOpen] = useState(false);
  const load = useCallback(() => { api.backups().then(setState, () => undefined); }, []);
  useEffect(load, [load]);
  if (!state) return null;
  const r = state.restored;
  const download = () => {
    toast("Making the backup…");
    const a = document.createElement("a");
    a.href = api.backupUrl;
    a.download = "";          // the station names the file
    a.click();
  };
  return (
    <Panel title="Backup">
      <p className="backup-lead">Your blocks, collections, schedule and settings in one file. Keep a copy off the station, in case its SD card fails.</p>
      <div className="controls">
        <button type="button" className="primary" onClick={download}>Download backup</button>
        <button type="button" onClick={() => { load(); setOpen(true); }}>Restore…</button>
      </div>
      <p className="dim small">No video files are in it, including ads and station IDs kept on the SD card. Neither are your AI, Jellyfin and TMDB keys.</p>
      {r && Date.now() / 1000 - r.at < RECENT_S && (
        <div className="setting-next">
          {r.ok ? <p className="small">Restored the backup from {when(r.created!)}.</p>
            : <p className="folder-error small">The last restore didn't work, so nothing was changed. {r.error}</p>}
          {!!r.missing?.length && <p className="folder-error small">Couldn't find {r.missing.join(", ")}. Add the folder that holds those films under Media library.</p>}
        </div>
      )}
      {open && <RestoreDrawer state={state} onClose={() => setOpen(false)} />}
    </Panel>
  );
}

function RestoreDrawer({ state, onClose }: { state: BackupState; onClose: () => void }) {
  const [picked, setPicked] = useState<BackupSummary | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [stage, setStage] = useState<"choose" | "restarting" | "by-hand">("choose");
  const file = useRef<HTMLInputElement>(null);

  // The station answers again once it has restarted with the backup in place.
  useEffect(() => {
    if (stage !== "restarting") return;
    const id = window.setInterval(() => {
      api.backups().then((s) => { if (s.restored && s.restored.at !== state.restored?.at) window.location.reload(); }, () => undefined);
    }, 2000);
    return () => window.clearInterval(id);
  }, [stage, state.restored]);

  const look = async (label: string, get: () => Promise<BackupSummary>) => {
    setBusy(label); setError(null);
    try { setPicked(await get()); } catch (e) { setError((e as Error).message); }
    setBusy(null);
  };
  const choose = (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    e.target.value = "";     // so the same file can be picked again
    if (f) look("file", () => api.uploadBackup(f));
  };
  const restore = async () => {
    setBusy("restore"); setError(null);
    try { setStage((await api.restoreBackup(picked!.name)).restarting ? "restarting" : "by-hand"); } catch (e) { setError((e as Error).message); }
    setBusy(null);
  };

  if (stage !== "choose") {
    return (
      <Drawer title="Restore" onClose={onClose}>
        {stage === "restarting"
          ? <p role="status">Restoring. The TV goes dark for about 20 seconds, and this page loads again when it's done.</p>
          : <p role="status">Ready. Stop the station and start it again to finish; the backup is put in place as it starts.</p>}
      </Drawer>
    );
  }
  if (picked) {
    return (
      <Drawer title="Restore this?" onClose={onClose} footer={<>
        <button type="button" className="primary" disabled={!!busy} onClick={restore}>{busy ? "Checking…" : "Restore"}</button>
        <button type="button" disabled={!!busy} onClick={() => { setPicked(null); setError(null); }}>Back</button>
      </>}>
        <dl className="backup-facts">
          <div><dt className="setting-label">Station</dt><dd className="setting-value">{picked.station}</dd></div>
          <div><dt className="setting-label">Made</dt><dd className="setting-value">{when(picked.created)}</dd></div>
          <div><dt className="setting-label">Holds</dt>
            <dd className="setting-value">{n(picked.titles, "program")}, {n(picked.blocks, "block")}, {n(picked.collections, "collection")}</dd></div>
        </dl>
        {picked.moved.map((m) => <p key={m.from} className="small">Films that were in <span className="mono">{m.from}</span> were found in <span className="mono">{m.to}</span>.</p>)}
        {picked.missing.map((f) => (
          <p key={f} className="folder-error small">Can't find <span className="mono">{f}</span> on this station. If it's on a USB drive, connect it and go Back. You can also add its folder after restoring.</p>
        ))}
        <p>This replaces the blocks, collections, schedule and settings the station has now. It saves a copy of them first, so you can undo it from this same list.</p>
        {error && <p className="folder-error" role="alert">{error}</p>}
      </Drawer>
    );
  }
  return (
    <Drawer title="Restore" onClose={onClose}>
      <div className="field">
        <span className="label">From a file</span>
        <input ref={file} type="file" accept=".zip,application/zip" hidden onChange={choose} aria-label="Backup file" />
        <div><button type="button" disabled={!!busy} onClick={() => file.current?.click()}>{busy === "file" ? "Checking…" : "Choose a backup file"}</button></div>
      </div>
      {error && <p className="folder-error" role="alert">{error}</p>}
      <div className="field">
        <span className="label">Saved on this station</span>
        {state.copies.length === 0 ? <span className="hint">None yet. The station saves one a day.</span> : (
          <ul className="folder-list">
            {state.copies.map((c) => (
              <li key={c.name}><button type="button" disabled={!!busy} onClick={() => look(c.name, () => api.backupSummary(c.name))}>
                {busy === c.name ? "Checking…" : `${when(c.created)}${c.kind === "before-restore" ? ", before a restore" : ""}`}<span aria-hidden="true">›</span>
              </button></li>
            ))}
          </ul>
        )}
        <span className="hint">One a day for the last week, for undoing a mistake. They're on the same SD card, so download one too.</span>
      </div>
    </Drawer>
  );
}
