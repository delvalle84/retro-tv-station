// Live station state shared by every page: status polling, a skew-corrected server clock, and toasts.
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { api, type Status } from "./api";

const POLL_MS = 2000;

interface Toast { id: number; level: "info" | "error"; msg: string }

interface StationCtx {
  status: Status | null;
  linkOk: boolean;
  tz: number;
  serverNow: () => number;
  refresh: () => void;
  toast: (msg: string, level?: Toast["level"]) => void;
  /** Run an API action with a toast on success/failure. Returns the result or undefined on failure. */
  act: <T>(label: string, fn: () => Promise<T>, describe?: (r: T) => string) => Promise<T | undefined>;
}

const Ctx = createContext<StationCtx | null>(null);

export function useStation(): StationCtx {
  const c = useContext(Ctx);
  if (!c) throw new Error("useStation outside StationProvider");
  return c;
}

/** Re-render on an interval; returns the current server time. */
export function useTick(ms = 1000): number {
  const { serverNow } = useStation();
  const [now, setNow] = useState(serverNow);
  useEffect(() => {
    const t = setInterval(() => setNow(serverNow()), ms);
    return () => clearInterval(t);
  }, [ms, serverNow]);
  return now;
}

export function StationProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<Status | null>(null);
  const [lastOk, setLastOk] = useState(0);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const skew = useRef(0);
  const polling = useRef(false);
  const [, force] = useState(0);

  const serverNow = useCallback(() => Date.now() / 1000 + skew.current, []);

  const refresh = useCallback(async () => {
    if (polling.current) return;
    polling.current = true;
    try {
      const t0 = Date.now();
      const s = await api.status();
      const rtt = (Date.now() - t0) / 1000;
      skew.current = s.server_time - (t0 / 1000 + rtt / 2);
      setStatus(s);
      setLastOk(Date.now());
    } catch {
      force((n) => n + 1);
    } finally {
      polling.current = false;
    }
  }, []);

  useEffect(() => {
    refresh();
    const t = setInterval(refresh, POLL_MS);
    const onVis = () => { if (!document.hidden) refresh(); };
    document.addEventListener("visibilitychange", onVis);
    return () => { clearInterval(t); document.removeEventListener("visibilitychange", onVis); };
  }, [refresh]);

  // Fetch immediately when the current entry ends, so the screen flips on time.
  useEffect(() => {
    const end = status?.on_air?.end;
    if (!end) return;
    const ms = (end - serverNow()) * 1000 + 300;
    if (ms <= 0 || ms > 6 * 3600 * 1000) return;
    const t = setTimeout(refresh, ms);
    return () => clearTimeout(t);
  }, [status?.on_air?.end, refresh, serverNow]);

  const toast = useCallback((msg: string, level: Toast["level"] = "info") => {
    const id = Date.now() + Math.random();
    setToasts((ts) => [...ts.slice(-3), { id, level, msg }]);
    setTimeout(() => setToasts((ts) => ts.filter((t) => t.id !== id)), level === "error" ? 8000 : 4000);
  }, []);

  const act = useCallback(async <T,>(label: string, fn: () => Promise<T>, describe?: (r: T) => string) => {
    try {
      const r = await fn();
      toast(describe ? `${label}: ${describe(r)}` : label);
      refresh();
      return r;
    } catch (e) {
      toast(`${label} failed: ${(e as Error).message}`, "error");
      return undefined;
    }
  }, [toast, refresh]);

  const value: StationCtx = {
    status, linkOk: Date.now() - lastOk < POLL_MS * 3, tz: status?.tz_offset_s ?? 0,
    serverNow, refresh, toast, act,
  };

  return (
    <Ctx.Provider value={value}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((t) => <div key={t.id} className={`toast ${t.level}`}>{t.msg}</div>)}
      </div>
    </Ctx.Provider>
  );
}
