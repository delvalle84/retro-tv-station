// Recurring programming blocks: a week-at-a-glance chart plus an editor.
import { useCallback, useEffect, useState } from "react";
import { api, type Block, type BlockIn, type Collection, type Series } from "../api";
import { DAYS, minToTime, timeToMin } from "../format";
import { useStation } from "../station";
import { Drawer, Empty, Field, Panel } from "../ui";
import { blockColor } from "./Guide";

const SWATCHES = ["#ffb238", "#f2681d", "#ef4130", "#3cc4bd", "#4FB3BF", "#8cc152", "#6c8ff0", "#c86dd7"];

const BLANK: BlockIn = {
  name: "", days: [0, 1, 2, 3, 4, 5, 6], start_min: 20 * 60, end_min: 23 * 60,
  filters: { collections: [], series: [], tags: [], year_min: null, year_max: null },
  priority: 0, color: SWATCHES[0], enabled: true, start_date: null, end_date: null, notes: null,
};

export function BlocksPage() {
  const { act } = useStation();
  const [blocks, setBlocks] = useState<Block[] | null>(null);
  const [collections, setCollections] = useState<Collection[]>([]);
  const [series, setSeries] = useState<Series[]>([]);
  const [editing, setEditing] = useState<{ id: number | null; value: BlockIn } | null>(null);
  const [dirty, setDirty] = useState(false);

  const load = useCallback(() => { api.blocks().then(setBlocks); }, []);
  useEffect(() => {
    load();
    api.collections().then(setCollections);
    api.series().then(setSeries);
  }, [load]);

  const describe = (b: Block) => {
    const f = b.filters;
    const parts = [
      ...f.collections.map((id) => collections.find((c) => c.id === id)?.name ?? `#${id}`),
      ...f.series.map((id) => series.find((s) => s.id === id)?.title ?? `#${id}`),
      ...f.tags.map((t) => `#${t}`),
    ];
    if (f.year_min || f.year_max) parts.push(`${f.year_min ?? "…"}–${f.year_max ?? "…"}`);
    return parts.join(" · ") || "Any program";
  };

  const apply = async () => {
    if (await act("Schedule rebuilt with current blocks", api.regenerate, (r) => `${r.scheduled} entries`)) setDirty(false);
  };

  return (
    <div className="blocks-page">
      <div className="toolbar">
        <button type="button" className="primary" onClick={() => setEditing({ id: null, value: structuredClone(BLANK) })}>New block</button>
        <button type="button" className={dirty ? "attention" : ""} onClick={apply}>
          {dirty ? "Apply changes to schedule" : "Rebuild schedule"}
        </button>
        {dirty && <span className="dim small">Block changes take effect after the program on air now.</span>}
      </div>

      <Panel num="01" title="Week at a glance">
        <WeekChart blocks={blocks ?? []} onOpen={(b) => setEditing({ id: b.id, value: { ...b } })} />
      </Panel>

      <Panel num="02" title="Programming blocks" aside={<span className="mono">{blocks?.length ?? 0} DEFINED</span>}>
        {blocks && blocks.length === 0 ? (
          <Empty title="No blocks yet">
            Without blocks the station runs a general rotation. Try “Saturday Morning Cartoons, Sat 07:00–11:00”, sourced from a Cartoons collection.
          </Empty>
        ) : (
          <ul className="block-list">
            {(blocks ?? []).map((b) => (
              <li key={b.id} className={b.enabled ? "" : "dimmed"}>
                <i className="swatch" style={{ background: blockColor(b.name, b.color ? { [b.name]: b.color } : undefined) }} />
                <div className="block-main">
                  <div className="card-title">
                    {b.name}{!b.enabled && <span className="badge">Off</span>}
                    {b.created_by === "director" && <span className="badge">Director</span>}
                    {(b.start_date || b.end_date) && <span className="badge">{b.start_date === b.end_date ? "One-off" : "Dated"}</span>}
                  </div>
                  <div className="mono small">
                    {b.days.length === 7 ? "Daily" : b.days.map((d) => DAYS[d]).join(" ")} · {minToTime(b.start_min)}–{minToTime(b.end_min)}
                    {b.start_date || b.end_date ? ` · ${b.start_date === b.end_date ? b.start_date : `${b.start_date ?? "…"} → ${b.end_date ?? "…"}`}` : ""}
                    {b.priority ? ` · priority ${b.priority}` : ""}
                  </div>
                  <div className="dim small">{describe(b)}</div>
                  {b.notes && <div className="block-notes small">{b.notes}</div>}
                </div>
                <div className="row-actions">
                  <button type="button" className="small" onClick={() => setEditing({ id: b.id, value: { ...b } })}>Edit</button>
                  <button type="button" className="small danger" onClick={async () => {
                    if (!confirm(`Delete “${b.name}”?`)) return;
                    await act("Block deleted", () => api.deleteBlock(b.id)); setDirty(true); load();
                  }}>Delete</button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Panel>

      {editing && (
        <BlockEditor initial={editing.value} isNew={editing.id == null} collections={collections} series={series}
                     onClose={() => setEditing(null)}
                     onSave={async (v) => {
                       const ok = await act(editing.id == null ? "Block created" : "Block saved",
                         () => (editing.id == null ? api.createBlock(v) : api.updateBlock(editing.id, v)));
                       if (ok !== undefined) { setEditing(null); setDirty(true); load(); }
                     }} />
      )}
    </div>
  );
}

function WeekChart({ blocks, onOpen }: { blocks: Block[]; onOpen: (b: Block) => void }) {
  // Split each block occurrence at midnight so it renders on the right rows.
  const segs: { day: number; start: number; end: number; b: Block }[] = [];
  for (const b of blocks.filter((x) => x.enabled)) {
    for (const d of b.days) {
      if (b.end_min > b.start_min) segs.push({ day: d, start: b.start_min, end: b.end_min, b });
      else {
        segs.push({ day: d, start: b.start_min, end: 1440, b });
        if (b.end_min > 0) segs.push({ day: (d + 1) % 7, start: 0, end: b.end_min, b });
      }
    }
  }
  return (
    <div className="week">
      <div className="week-scale">
        <span />
        {[0, 3, 6, 9, 12, 15, 18, 21].map((h) => <span key={h} style={{ left: `${(h / 24) * 100}%` }}>{String(h).padStart(2, "0")}</span>)}
      </div>
      {DAYS.map((name, d) => (
        <div key={d} className="week-row">
          <span className="week-day">{name}</span>
          <div className="week-track">
            {segs.filter((s) => s.day === d).map((s, i) => (
              <button key={i} type="button" className="week-seg" title={`${s.b.name} ${minToTime(s.b.start_min)}–${minToTime(s.b.end_min)}`}
                      style={{ left: `${(s.start / 1440) * 100}%`, width: `${((s.end - s.start) / 1440) * 100}%`,
                               ["--block" as string]: blockColor(s.b.name, s.b.color ? { [s.b.name]: s.b.color } : undefined) }}
                      onClick={() => onOpen(s.b)}>
                <span>{s.b.name}</span>
              </button>
            ))}
          </div>
        </div>
      ))}
      <div className="dim small week-note">Unblocked time runs the general rotation. When blocks overlap, the higher priority wins.</div>
    </div>
  );
}

function BlockEditor({ initial, isNew, collections, series, onClose, onSave }: {
  initial: BlockIn; isNew: boolean; collections: Collection[]; series: Series[];
  onClose: () => void; onSave: (v: BlockIn) => void;
}) {
  const [v, setV] = useState<BlockIn>(initial);
  const [tags, setTags] = useState(initial.filters.tags.join(", "));
  const toggle = <T,>(xs: T[], x: T) => (xs.includes(x) ? xs.filter((y) => y !== x) : [...xs, x]);
  const setF = (patch: Partial<BlockIn["filters"]>) => setV((x) => ({ ...x, filters: { ...x.filters, ...patch } }));
  const crosses = v.end_min <= v.start_min;

  const submit = () => onSave({
    name: v.name.trim(), days: v.days, start_min: v.start_min, end_min: v.end_min, priority: v.priority,
    color: v.color, enabled: v.enabled, start_date: v.start_date, end_date: v.end_date, notes: v.notes,
    filters: { ...v.filters, tags: tags.split(",").map((t) => t.trim().toLowerCase()).filter(Boolean) },
  });

  return (
    <Drawer title={isNew ? "New programming block" : `Edit ${initial.name}`} onClose={onClose}
            footer={<button type="button" className="primary" disabled={!v.name.trim() || v.days.length === 0} onClick={submit}>
              {isNew ? "Create block" : "Save block"}</button>}>
      <Field label="Name"><input value={v.name} onChange={(e) => setV({ ...v, name: e.target.value })} placeholder="Late Night Horror" /></Field>

      <div className="field">
        <span className="label">Days</span>
        <div className="chips">
          {DAYS.map((d, i) => (
            <button key={d} type="button" className={`chip-toggle ${v.days.includes(i) ? "on" : ""}`} aria-pressed={v.days.includes(i)}
                    onClick={() => setV({ ...v, days: toggle(v.days, i).sort() })}>{d}</button>
          ))}
          <button type="button" className="chip-toggle ghost" onClick={() => setV({ ...v, days: [0, 1, 2, 3, 4, 5, 6] })}>Every day</button>
        </div>
      </div>

      <div className="field-row">
        <Field label="Starts"><input type="time" value={minToTime(v.start_min)} onChange={(e) => setV({ ...v, start_min: timeToMin(e.target.value) })} /></Field>
        <Field label="Ends" hint={crosses ? "Runs past midnight into the next day." : undefined}>
          <input type="time" value={minToTime(v.end_min)} onChange={(e) => setV({ ...v, end_min: timeToMin(e.target.value) })} />
        </Field>
      </div>

      <div className="field-row">
        <Field label="From date" hint="Optional: for one-off or seasonal blocks.">
          <input type="date" value={v.start_date ?? ""} onChange={(e) => setV({ ...v, start_date: e.target.value || null })} />
        </Field>
        <Field label="Until date">
          <input type="date" value={v.end_date ?? ""} onChange={(e) => setV({ ...v, end_date: e.target.value || null })} />
        </Field>
      </div>

      <div className="field">
        <span className="label">Program sources</span>
        <span className="hint">A program qualifies if it's in any selected collection, series or tag. Leave all empty for any program.</span>
      </div>
      <div className="field">
        <span className="label">Collections</span>
        <div className="chips">
          {collections.length === 0 && <span className="dim small">None yet: create them in Library → Collections.</span>}
          {collections.map((c) => (
            <button key={c.id} type="button" className={`chip-toggle ${v.filters.collections.includes(c.id) ? "on" : ""}`}
                    onClick={() => setF({ collections: toggle(v.filters.collections, c.id) })}>{c.name}</button>
          ))}
        </div>
      </div>
      <div className="field">
        <span className="label">Series</span>
        <div className="chips">
          {series.length === 0 && <span className="dim small">No series detected.</span>}
          {series.map((s) => (
            <button key={s.id} type="button" className={`chip-toggle ${v.filters.series.includes(s.id) ? "on" : ""}`}
                    onClick={() => setF({ series: toggle(v.filters.series, s.id) })}>{s.title}</button>
          ))}
        </div>
      </div>
      <Field label="Tags" hint="Comma separated."><input value={tags} onChange={(e) => setTags(e.target.value)} placeholder="horror, b-movie" /></Field>
      <div className="field-row">
        <Field label="Year from"><input inputMode="numeric" value={v.filters.year_min ?? ""} onChange={(e) => setF({ year_min: e.target.value ? Number(e.target.value) : null })} placeholder="Any" /></Field>
        <Field label="Year to"><input inputMode="numeric" value={v.filters.year_max ?? ""} onChange={(e) => setF({ year_max: e.target.value ? Number(e.target.value) : null })} placeholder="Any" /></Field>
      </div>

      <div className="field-row">
        <Field label="Priority" hint="Higher wins when blocks overlap.">
          <input type="number" value={v.priority} onChange={(e) => setV({ ...v, priority: Number(e.target.value) || 0 })} />
        </Field>
        <Field label="Status">
          <select value={v.enabled ? "1" : "0"} onChange={(e) => setV({ ...v, enabled: e.target.value === "1" })}>
            <option value="1">Active</option><option value="0">Off</option>
          </select>
        </Field>
      </div>
      <Field label="Notes" hint="Why this block exists.">
        <textarea rows={2} value={v.notes ?? ""} onChange={(e) => setV({ ...v, notes: e.target.value || null })} />
      </Field>
      <div className="field">
        <span className="label">Guide color</span>
        <div className="chips">
          {SWATCHES.map((c) => (
            <button key={c} type="button" className={`swatch-btn ${v.color === c ? "on" : ""}`} style={{ background: c }}
                    aria-label={`Color ${c}`} aria-pressed={v.color === c} onClick={() => setV({ ...v, color: c })} />
          ))}
        </div>
      </div>
    </Drawer>
  );
}
