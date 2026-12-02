// Formatting in *station* time: the server's timezone, not the viewer's.

export const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const JS_DAYS = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"];
const MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"];

export const pad = (n: number) => String(n).padStart(2, "0");

/** A Date whose UTC fields read as station-local wall-clock time. */
export const stationDate = (ts: number, tz: number) => new Date((ts + tz) * 1000);

export function hms(sec: number): string {
  sec = Math.max(0, Math.floor(sec));
  return `${Math.floor(sec / 3600)}:${pad(Math.floor(sec / 60) % 60)}:${pad(sec % 60)}`;
}

export function dur(sec: number | null | undefined): string {
  if (sec == null) return "—";
  sec = Math.round(sec);
  if (sec >= 3600) return `${Math.floor(sec / 3600)}h ${pad(Math.floor(sec / 60) % 60)}m`;
  if (sec >= 600) return `${Math.round(sec / 60)} min`; // "19:00" would read as a clock time
  if (sec >= 60) return `${Math.floor(sec / 60)}:${pad(sec % 60)}`;
  return `0:${pad(sec)}`;
}

export function hm(ts: number, tz: number): string {
  const d = stationDate(ts, tz);
  return `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
}

export function hmsClock(ts: number, tz: number): string {
  const d = stationDate(ts, tz);
  return `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}`;
}

export function dayName(ts: number, tz: number): string {
  return JS_DAYS[stationDate(ts, tz).getUTCDay()];
}

export function dayHm(ts: number, tz: number): string {
  return `${JS_DAYS[stationDate(ts, tz).getUTCDay()]} ${hm(ts, tz)}`;
}

export function longDate(ts: number, tz: number): string {
  const d = stationDate(ts, tz);
  return `${JS_DAYS[d.getUTCDay()]} ${pad(d.getUTCDate())} ${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}`;
}

export function shortDate(ts: number, tz: number): string {
  const d = stationDate(ts, tz);
  return `${JS_DAYS[d.getUTCDay()]} ${pad(d.getUTCDate())} ${MONTHS[d.getUTCMonth()]}`;
}

export function relDays(ts: number | null, now: number): string {
  if (!ts) return "Never";
  const days = (now - ts) / 86400;
  if (days < 0) return "Scheduled";
  if (days < 1 / 24) return `${Math.max(1, Math.round(days * 1440))}m ago`;
  if (days < 1) return `${Math.round(days * 24)}h ago`;
  return `${Math.round(days)}d ago`;
}

export function tzLabel(off: number): string {
  const a = Math.abs(off);
  return `UTC${off >= 0 ? "+" : "−"}${pad(Math.floor(a / 3600))}:${pad(Math.floor(a / 60) % 60)}`;
}

/** Epoch seconds of station-local midnight for the day containing ts. */
export function stationMidnight(ts: number, tz: number): number {
  return Math.floor((ts + tz) / 86400) * 86400 - tz;
}

export const minToTime = (m: number) => `${pad(Math.floor(m / 60) % 24)}:${pad(m % 60)}`;
export const timeToMin = (s: string) => {
  const [h, m] = s.split(":").map(Number);
  return (h || 0) * 60 + (m || 0);
};

export function episodeLabel(e: { season: number | null; episode: number | null }): string {
  if (e.episode == null) return "";
  return `S${pad(e.season ?? 1)}E${pad(e.episode)}`;
}

export const KIND_LABEL: Record<string, string> = {
  program: "Program", short: "Short Subject", commercial: "Commercial",
  bumper: "Station ID", slate: "Stand By", off_air: "Off the air",
};
