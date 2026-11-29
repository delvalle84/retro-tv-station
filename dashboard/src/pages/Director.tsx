// Programming Director: a conversation console with the AI director, its live actions, and an audit log.
import { useCallback, useEffect, useRef, useState } from "react";
import { api, type DirectorAction, type DirectorConversation, type DirectorStatus, type MeetingsState } from "../api";
import { dayHm, hmsClock, relDays } from "../format";
import { useStation } from "../station";
import { Panel, Segmented } from "../ui";

const SUGGESTIONS = [
  "Make tonight a 1980s science-fiction marathon.",
  "Play obscure horror movies after midnight.",
  "Create a Saturday morning cartoon block with vintage commercials.",
  "Don't repeat what's on now for another 30 days.",
  "Why is the next program on?",
  "Review the coming week and plan around any holidays.",
];

/** The director writes **bold** for names of things; show it as bold rather than asterisks. */
function rich(text: string) {
  return text.split(/(\*\*[^*]+\*\*)/).map((part, i) =>
    part.startsWith("**") && part.endsWith("**") ? <strong key={i}>{part.slice(2, -2)}</strong> : part);
}

const STORAGE_KEY = "director.conversation";
const load = () => { try { return localStorage.getItem(STORAGE_KEY); } catch { return null; } };
const save = (id: string | null) => { try { id ? localStorage.setItem(STORAGE_KEY, id) : localStorage.removeItem(STORAGE_KEY); } catch { /* private mode */ } };

export function DirectorPage() {
  const { tz, serverNow, toast, refresh } = useStation();
  const [status, setStatus] = useState<DirectorStatus | null>(null);
  const [convId, setConvId] = useState<string | null>(load);
  const [conv, setConv] = useState<DirectorConversation | null>(null);
  const [history, setHistory] = useState<{ conversation_id: string; updated: number; first: string | null }[]>([]);
  const [actions, setActions] = useState<DirectorAction[]>([]);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const logEnd = useRef<HTMLDivElement>(null);
  const wasBusy = useRef(false);

  const busy = !!status?.busy || sending;

  const poll = useCallback(async () => {
    const st = await api.directorStatus().catch(() => null);
    if (st) setStatus(st);
    if (convId) {
      const c = await api.directorConversation(convId).catch(() => null);
      if (c) setConv(c);
    }
    if (wasBusy.current && st && !st.busy) {
      // A turn just finished: refresh the side lists and the station status.
      api.directorActions().then(setActions).catch(() => {});
      api.directorConversations().then(setHistory).catch(() => {});
      refresh();
      if (st.last_error) toast(`Director: ${st.last_error.msg}`, "error");
    }
    wasBusy.current = !!st?.busy;
  }, [convId, refresh, toast]);

  useEffect(() => {
    poll();
    api.directorActions().then(setActions).catch(() => {});
    api.directorConversations().then(setHistory).catch(() => {});
  }, [poll]);

  useEffect(() => {
    const t = setInterval(poll, busy ? 1000 : 5000);
    return () => clearInterval(t);
  }, [poll, busy]);

  useEffect(() => { logEnd.current?.scrollIntoView({ block: "end" }); }, [conv?.items.length]);

  const send = async (text: string) => {
    if (!text.trim() || busy) return;
    setSending(true);
    try {
      const r = await api.directorSend(text.trim(), convId);
      setConvId(r.conversation_id);
      save(r.conversation_id);
      setDraft("");
      wasBusy.current = true;
      setStatus((s) => (s ? { ...s, busy: true } : s));
      setTimeout(poll, 300);
    } catch (e) {
      toast(`Director: ${(e as Error).message}`, "error");
    } finally {
      setSending(false);
    }
  };

  const newConversation = () => { setConvId(null); setConv(null); save(null); };
  const open = (id: string) => { setConvId(id); save(id); };
  const now = serverNow();

  if (status && !status.available) return <Setup status={status} />;

  const items = conv?.items ?? [];
  const thinking = busy && (items.length === 0 || items[items.length - 1].type !== "assistant");

  return (
    <div className="director-page">
      <div className="director-main">
        <Panel num="01" title="Programming Director" className="director-console"
               aside={<span className="mono">{status ? `${status.model} · ${status.effort}` : "…"}</span>}>
          <div className="director-log" aria-live="polite">
            {items.length === 0 && !busy && (
              <div className="director-empty">
                <div className="empty-title">Tell the director what you want on the air.</div>
                <p className="dim">It builds blocks, curates collections, tags and holds programs, and explains every decision.
                  It never touches playback timing, and the station keeps broadcasting if it goes offline.</p>
              </div>
            )}
            {items.map((it, i) => {
              if (it.type === "user") {
                return <div key={i} className="d-user"><span className="d-who mono">OWNER {hmsClock(it.ts, tz)}</span><p>{it.text}</p></div>;
              }
              if (it.type === "assistant") {
                return <div key={i} className="d-assistant"><span className="d-who mono">DIRECTOR</span>
                  {it.text.split(/\n{2,}/).map((p, j) => <p key={j}>{rich(p)}</p>)}</div>;
              }
              return (
                <div key={i} className={`d-action mono ${it.pending ? "pending" : it.ok ? "ok" : "fail"}`}>
                  <span className="glyph" aria-hidden="true">{it.pending ? "◌" : it.ok ? "▸" : "✕"}</span>
                  <span>{it.summary}</span>
                </div>
              );
            })}
            {thinking && <div className="d-action mono pending"><span className="glyph spin" aria-hidden="true">◌</span><span>Working…</span></div>}
            <div ref={logEnd} />
          </div>

          <div className="suggestions" aria-label="Example requests">
            {SUGGESTIONS.map((s) => (
              <button key={s} type="button" className="chip-toggle" disabled={busy} onClick={() => send(s)}>{s}</button>
            ))}
          </div>
          <form className="director-input" onSubmit={(e) => { e.preventDefault(); send(draft); }}>
            <textarea rows={2} value={draft} placeholder="e.g. Sunday afternoons should be space exploration documentaries"
                      onChange={(e) => setDraft(e.target.value)} disabled={busy} aria-label="Request for the director"
                      onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(draft); } }} />
            <button type="submit" className="primary" disabled={busy || !draft.trim()}>{busy ? "Working…" : "Transmit"}</button>
          </form>
          {conv && conv.tokens.input + conv.tokens.output > 0 && (
            <div className="dim small mono token-line">
              This conversation: {(conv.tokens.input / 1000).toFixed(1)}k in · {(conv.tokens.cache_read / 1000).toFixed(1)}k cached · {(conv.tokens.output / 1000).toFixed(1)}k out
            </div>
          )}
        </Panel>
        <div className="director-pair">
          <Panel num="03" title="Conversations" aside={<button type="button" className="small" onClick={newConversation} disabled={busy}>New</button>}>
            {history.length === 0 ? <p className="dim small">No conversations yet.</p> : (
              <ul className="conv-list">
                {history.map((h) => (
                  <li key={h.conversation_id}>
                    <button type="button" className={h.conversation_id === convId ? "on" : ""} onClick={() => open(h.conversation_id)}>
                      <span className="conv-title">{h.first ?? "Untitled"}</span>
                      <span className="mono dim small">{relDays(h.updated, now)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
          <Panel num="04" title="Changes made">
            {actions.length === 0 ? <p className="dim small">The director hasn't changed anything yet.</p> : (
              <ol className="audit mono">
                {actions.map((a, i) => (
                  <li key={i} className={a.ok ? "" : "fail"}>
                    <span className="dim">{relDays(a.created_at, now)}</span><span>{a.summary}</span>
                  </li>
                ))}
              </ol>
            )}
          </Panel>
        </div>
      </div>

      <div className="director-side">
        <MeetingsPanel busy={busy} onOpen={(id) => { open(id); wasBusy.current = true; setTimeout(poll, 300); }} />
      </div>
    </div>
  );
}

const CADENCE_LABEL: Record<number, string> = { 3: "Every 3 days", 7: "Weekly", 14: "Every 2 weeks" };

/** Scheduled programming meetings: the director plans specials on its own and leaves a memo. */
function MeetingsPanel({ busy, onOpen }: { busy: boolean; onOpen: (conversationId: string) => void }) {
  const { tz, serverNow, toast } = useStation();
  const [state, setState] = useState<MeetingsState | null>(null);
  const reload = useCallback(() => api.meetings().then(setState).catch(() => {}), []);
  useEffect(() => {
    reload();
    const t = setInterval(reload, 15000);
    return () => clearInterval(t);
  }, [reload]);
  if (!state) return null;

  const s = state.settings;
  const value = s.enabled ? String(s.every_days) : "off";
  const options = [{ value: "off", label: "Off" }, ...state.cadences.map((d) => ({ value: String(d), label: CADENCE_LABEL[d] ?? `${d} days` }))];
  const choose = async (v: string) => {
    const body = v === "off" ? { enabled: false } : { enabled: true, every_days: Number(v) };
    try { setState(await api.setMeetings(body)); } catch (e) { toast(`Meetings: ${(e as Error).message}`, "error"); }
  };
  const holdNow = async () => {
    try { const r = await api.holdMeeting(); onOpen(r.conversation_id); setTimeout(reload, 1000); }
    catch (e) { toast(`Meeting: ${(e as Error).message}`, "error"); }
  };
  const latest = state.meetings[0];
  const now = serverNow();
  const when = state.running ? "A meeting is in progress now."
    : state.next_due ? `Next meeting ${dayHm(state.next_due, tz)}.`
    : "Off: the weekly lineup stays as it is.";

  return (
    <Panel num="02" title="Programming meetings"
           aside={<button type="button" className="small" onClick={holdNow} disabled={busy}>Hold one now</button>}>
      <div className="field">
        <div><Segmented label="How often the director meets" value={value} options={options} onChange={choose} /></div>
        <span className="hint">
          On its own schedule, the director reviews the lineup and plans one or two special presentations for the
          days ahead: themed double features, marathons, holiday nights. They take over a regular slot once, then expire.
        </span>
        <span className="hint mono">{when}</span>
        {state.last_error && s.enabled && (
          <span className="hint mono warn-text">Last attempt didn't start: {state.last_error} It will try again shortly.</span>
        )}
      </div>
      {latest && (
        <div className="memo">
          <span className="label">Latest memo · {relDays(latest.started, now)}</span>
          {latest.memo ? latest.memo.split(/\n+/).filter(Boolean).map((p, i) => <p key={i}>{rich(p)}</p>)
                       : <p className="dim">{state.running ? "Still working…" : "No memo was written."}</p>}
          <button type="button" className="link-button small" onClick={() => onOpen(latest.conversation_id)}>Open the full meeting</button>
        </div>
      )}
    </Panel>
  );
}

function Setup({ status }: { status: DirectorStatus }) {
  return (
    <Panel num="01" title="Programming Director · Offline">
      <div className="setup">
        <p className="setup-lead">{status.reason}</p>
        <p>The station is broadcasting normally on its rules and blocks. The director is optional; it adds AI programming on top.</p>
        <ol>
          <li>Create an API key in the Claude Console (console.anthropic.com).</li>
          <li>In a PowerShell window, store it for your user account (paste your key in place of the placeholder):
            <pre className="mono">setx ANTHROPIC_API_KEY "your-key-here"</pre>
          </li>
          <li>Close that window, open a new one, and restart the station.</li>
        </ol>
        <p className="dim small">Prefer a local model? Set <span className="mono">base_url</span> and <span className="mono">model</span> under
          <span className="mono"> [director]</span> in config/station.toml to point at an Anthropic-compatible local server.</p>
      </div>
    </Panel>
  );
}
