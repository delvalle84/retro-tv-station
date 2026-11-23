// Shared building blocks: panels, drawer, thumbnails, and the media picker used for overrides.
import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, type Media } from "./api";
import { dur, episodeLabel, KIND_LABEL } from "./format";

export function Panel({ num, title, aside, children, className = "" }: {
  num?: string; title: string; aside?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section className={`panel ${className}`}>
      <div className="panel-head">
        <h2 data-num={num}><span className="slashes" aria-hidden="true">//</span>{title}</h2>
        {aside && <div className="panel-aside">{aside}</div>}
      </div>
      <div className="panel-body">{children}</div>
    </section>
  );
}

export function Thumb({ mediaId, alt = "", className = "" }: { mediaId: number | null; alt?: string; className?: string }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [mediaId]);
  if (mediaId == null || failed) return <div className={`thumb thumb-empty ${className}`} aria-hidden="true" />;
  return (
    <img className={`thumb ${className}`} src={api.thumbUrl(mediaId)} alt={alt} loading="lazy"
         onError={() => setFailed(true)} />
  );
}

export function Drawer({ title, onClose, children, footer }: {
  title: string; onClose: () => void; children: ReactNode; footer?: ReactNode;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="drawer-scrim" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <aside className="drawer" role="dialog" aria-modal="true" aria-label={title}>
        <div className="drawer-head">
          <h2>{title}</h2>
          <button type="button" className="ghost" onClick={onClose} aria-label="Close">Close ✕</button>
        </div>
        <div className="drawer-body">{children}</div>
        {footer && <div className="drawer-foot">{footer}</div>}
      </aside>
    </div>
  );
}

export function Field({ label, children, hint }: { label: string; children: ReactNode; hint?: ReactNode }) {
  return (
    <label className="field">
      <span className="label">{label}</span>
      {children}
      {hint && <span className="hint">{hint}</span>}
    </label>
  );
}

export function Segmented<T extends string>({ value, options, onChange, label }: {
  value: T; options: { value: T; label: string }[]; onChange: (v: T) => void; label: string;
}) {
  return (
    <div className="segmented" role="radiogroup" aria-label={label}>
      {options.map((o) => (
        <button key={o.value} type="button" role="radio" aria-checked={value === o.value}
                className={value === o.value ? "on" : ""} onClick={() => onChange(o.value)}>
          {o.label}
        </button>
      ))}
    </div>
  );
}

/** Search the library and pick one item. Used for "Replace with…" and "Schedule program". */
export function MediaPicker({ onPick, kinds = "program" }: { onPick: (m: Media) => void; kinds?: string }) {
  const [q, setQ] = useState("");
  const [items, setItems] = useState<Media[]>([]);
  const [loading, setLoading] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => { input.current?.focus(); }, []);
  useEffect(() => {
    let live = true;
    setLoading(true);
    const t = setTimeout(() => {
      api.media({ q, kind: kinds === "any" ? undefined : kinds, status: "available", limit: 40 })
        .then((r) => { if (live) setItems(r.items); })
        .finally(() => { if (live) setLoading(false); });
    }, 180);
    return () => { live = false; clearTimeout(t); };
  }, [q, kinds]);

  return (
    <div className="picker">
      <input ref={input} type="search" placeholder="Search titles, series, tags…" value={q}
             onChange={(e) => setQ(e.target.value)} aria-label="Search library" />
      <ul className="picker-list" aria-busy={loading}>
        {items.map((m) => (
          <li key={m.id}>
            <button type="button" onClick={() => onPick(m)}>
              <Thumb mediaId={m.id} />
              <span className="picker-title">
                {m.title}
                <span className="sub">
                  {m.series_title ? `${m.series_title} ${episodeLabel(m)} · ` : ""}{KIND_LABEL[m.kind]}{m.year ? ` · ${m.year}` : ""}
                </span>
              </span>
              <span className="mono dim">{dur(m.duration_s)}</span>
            </button>
          </li>
        ))}
        {!loading && items.length === 0 && <li className="empty">No matches.</li>}
      </ul>
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty-state">
      <div className="empty-title">{title}</div>
      {children && <div className="empty-body">{children}</div>}
    </div>
  );
}
