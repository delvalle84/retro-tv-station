// Who made it and who's in it: from TMDB or Jellyfin when the station has that, else picked out of the write-up.
import { useEffect, useState, type FormEvent } from "react";
import { api, type Entry, type TmdbState } from "../api";
import { useStation } from "../station";
import { synopsis } from "./OnAir";

/** A write-up as sentences. A full stop after an initial or a title ("Edgar G. Ulmer", "Dr. No") doesn't end one. */
function sentences(s: string): string[] {
  const out: string[] = [];
  let from = 0;
  for (const m of s.matchAll(/[.!?]["'”’]?\s+(?=["'“‘]?[A-Z0-9])/g)) {
    if (m[0][0] === "." && /(^|[\s.(])([A-Z]|Dr|Mr|Mrs|Ms|Jr|Sr|St|vs|No)$/.test(s.slice(from, m.index))) continue;
    out.push(s.slice(from, m.index! + m[0].trimEnd().length));
    from = m.index! + m[0].length;
  }
  return [...out, s.slice(from)].filter(Boolean);
}

const NAMES_PEOPLE = /\b([Dd]irect(s|ed)|[Ss]tars|[Ss]tarring)\b/;

/** The story on its own, and the sentences that say who made it. The first sentence is always story. */
export function story(e: Entry): { plot: string; credits: string } {
  const parts = sentences(synopsis(e));
  const credit = parts.map((s, i) => i > 0 && NAMES_PEOPLE.test(s));
  return { plot: parts.filter((_, i) => !credit[i]).join(" "), credits: parts.filter((_, i) => credit[i]).join(" ") };
}

export const directedBy = (e: Entry) => (e.credits?.director.length ? `Directed by ${e.credits.director.join(" and ")}` : "");

export function Cast({ entry }: { entry: Entry }) {
  const c = entry.credits;
  const said = c?.cast.length || c?.director.length ? "" : story(entry).credits;
  if (!said && !c?.cast.length && !c?.links.length) return null;
  return (
    <section className="cast" aria-label="Cast and more">
      {!!c?.cast.length && (
        <>
          <h3>Cast</h3>
          <ul>{c.cast.map(([name, part]) => <li key={name}><b>{name}</b>{part && <span>{part}</span>}</li>)}</ul>
        </>
      )}
      {said && <p>{said}</p>}
      {!!c?.links.length && (
        <p className="cast-links">More about {entry.series_title ? "this show" : "this film"}:{" "}
          {c.links.map((l, i) => <span key={l.url}>{i > 0 && " · "}<a href={l.url} target="_blank" rel="noreferrer">{l.name}</a></span>)}
        </p>
      )}
    </section>
  );
}

/* ---------- The TMDB key, in the Media library drawer ---------- */

export function useTmdb(): [TmdbState | null, (s: TmdbState) => void] {
  const [state, setState] = useState<TmdbState | null>(null);
  useEffect(() => { api.tmdb().then(setState, () => undefined); }, []);
  return [state, setState];
}

export const tmdbSummary = (s: TmdbState | null) =>
  !s ? "…" : s.connected ? `TMDB: ${s.found.toLocaleString()} titles${s.done < s.total ? `, still looking (${s.done.toLocaleString()} of ${s.total.toLocaleString()})` : ""}` : "Not connected";

export function TmdbSection({ state, onState }: { state: TmdbState | null; onState: (s: TmdbState) => void }) {
  const { act } = useStation();
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const connect = async (e?: FormEvent) => {
    e?.preventDefault();
    if (busy || !key.trim()) return;
    setBusy(true);
    const s = await act("TMDB", () => api.connectTmdb(key.trim()), () => "connected");
    setBusy(false);
    if (s) { setKey(""); onState(s); }
  };
  const disconnect = async () => {
    if (!confirm("Disconnect TMDB? Casts already found are kept.")) return;
    const s = await act("TMDB", api.disconnectTmdb, () => "disconnected");
    if (s) onState(s);
  };
  return (
    <section className="drawer-section" data-setting="tmdb" tabIndex={-1} aria-label="Cast and directors">
      <h3>Cast and directors</h3>
      {!state ? <p className="dim small">Loading…</p> : state.connected ? (
        <>
          <p className="small">Connected to The Movie Database. {state.found.toLocaleString()} of {state.total.toLocaleString()} titles have a cast or director
            {state.done < state.total ? `, and it's still looking (${state.done.toLocaleString()} checked).` : "."}</p>
          {state.error && <p className="folder-error small" role="alert">{state.error}</p>}
          <div className="controls"><button type="button" className="danger" onClick={disconnect}>Disconnect TMDB</button></div>
        </>
      ) : (
        <>
          <p className="dim small">The station can show who directed each film and who's in it, with links to read more. It gets them from The Movie Database, which is free for personal use.</p>
          <div className="field">
            <label className="label" htmlFor="tmdb-key">TMDB key</label>
            {/* Not a form of its own: this sits inside the drawer's. */}
            <input id="tmdb-key" type="password" value={key} autoComplete="off" onChange={(e) => setKey(e.target.value)}
                   onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); connect(); } }} />
            <span className="hint">
              Make an account at themoviedb.org, then copy the API key from <a href="https://www.themoviedb.org/settings/api" target="_blank" rel="noreferrer">its settings</a>.
              The station only sends it titles and years.
            </span>
          </div>
          <div><button type="button" disabled={busy || !key.trim()} onClick={() => connect()}>{busy ? "Checking…" : "Connect TMDB"}</button></div>
        </>
      )}
      <p className="dim small">This product uses the TMDB API but is not endorsed or certified by TMDB.</p>
    </section>
  );
}
