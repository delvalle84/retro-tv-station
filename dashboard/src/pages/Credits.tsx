// Who made it and who's in it: from Wikipedia or Jellyfin when the station has that, else picked out of the write-up.
import type { Entry } from "../api";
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
      {said && <><h3>Cast and crew</h3><p>{said}</p></>}
      {!!c?.links.length && (
        <p className="cast-links">More about {entry.series_title ? "this show" : "this film"}:{" "}
          {c.links.map((l, i) => <span key={l.url}>{i > 0 && " · "}<a href={l.url} target="_blank" rel="noreferrer">{l.name}</a></span>)}
        </p>
      )}
    </section>
  );
}
