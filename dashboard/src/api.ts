// Typed client for the station API. Types mirror station/api/*.py.

export type Kind = "program" | "short" | "commercial" | "bumper";
export type EntryKind = Kind | "slate" | "off_air";

export interface Entry {
  id: number;
  start: number;
  end: number;
  duration: number;
  kind: EntryKind;
  media_id: number | null;
  in_point: number;
  block: string | null;
  title: string;
  media_duration: number | null;
  available: boolean;
  width: number | null;
  height: number | null;
  video_codec: string | null;
  audio_codec: string | null;
  locked: boolean;
  source: string;
  reason: string | null;
  year: number | null;
  season: number | null;
  episode: number | null;
  series_id: number | null;
  series_title: string | null;
  info?: string | null;
  credits: Credits | null;       // null in the guide's list; a single entry has it
}

/** cast: [name, part] in billing order. */
export interface Credits { director: string[]; cast: [string, string][]; links: { name: string; url: string }[] }

export type TitleCardStyle = "feature" | "lower_third" | "listing" | "pattern";
export type SubtitleStyle = "outline" | "shadow" | "film" | "band";
export type NightShow = "pattern_dark" | "pattern" | "static" | "dark";
export type NightPattern = "transmitter" | "monoscope" | "electronic";
export interface Picture {
  black_and_white: boolean;
  auto: boolean;
  sharpen: number;
  contrast: number;
  brightness: number;
  gamma: number;
  white_limit: number;   // % of full white; 100 = off
  fill: number;          // widescreen: 0 = whole picture with bars, 1 = fills the screen
  trim_bars: boolean;    // cut off black bars recorded into the video
  margin: number;        // % smaller the picture is drawn, for a set that hides the edges
  title_card: boolean;   // show what's on as a program starts
  title_card_style: TitleCardStyle;
  coming_up: number;     // full-screen list of what's next, during breaks: 0 = never, 1 = most, 2 = every
  leveller: number;      // volume: 0 = off, 1 = normal, 2 = loud
  night_show: NightShow;       // what the TV shows while the station is off the air
  night_pattern: NightPattern;
  night_sound: boolean;
  subtitle_style: SubtitleStyle;
  subtitle_size: number;       // % of normal
  subtitle_height: number;     // % of the screen up from the bottom
}

/** The automatic correction for the program on air. */
export interface AutoNow {
  title: string; measured: boolean; contrast: number; brightness: number; gamma: number; sharpen_scale: number;
}

export interface PictureState {
  settings: Picture; defaults: Picture; live: boolean;
  auto_now: AutoNow | null;
  measured: { done: number; total: number };
  bars: { done: number; total: number; found: number };   // files looked at for recorded black bars
  program: { title: string; series: boolean; fill: number | null } | null;   // on air now; fill null = the station's
}

export interface EngineState {
  mode: "starting" | "on_air" | "slate" | "off_air" | "recovering" | "offline";   // off_air: signed off for the night
  backend: string;
  player_alive: boolean;
  current_entry_id: number | null;
  uptime_s: number;
  player_restarts: number;
  drift_corrections: number;
  last_error: { ts: number; msg: string } | null;
  log: { ts: number; level: "info" | "warn" | "error"; msg: string }[];
}

export interface Status {
  station: { name: string; channel: number; tagline: string };
  server_time: number;
  tz_offset_s: number;
  on_air: (Entry & { position: number }) | null;
  next_program: Entry | null;
  later: Entry[];
  engine: EngineState | null;
  library: { counts: Partial<Record<Kind, number>>; unavailable: number };
  schedule: { coverage_end: number | null };
  update: string | null;   // a newer version that can be installed
  scan: { running: boolean; read: number; error: string | null; finished: number | null };   // looking for new files
  welcome: { done: string[] } | null;   // the getting-started list, until it's put away
}

export interface UpdateState {
  version: string;
  available: string | null; notes: string | null; url: string | null;
  checked: number | null; error: string | null;
  blocked: string | null;          // why this copy can't update itself
  step: string | null;             // what an install is doing now
  install_error: string | null;
  last: { state: "trying" | "done" | "failed"; from: string; to: string; at: number } | null;
}

/** What a backup holds. missing: its library folders that aren't on this station; moved: found under another name. */
export interface BackupSummary {
  name: string; created: number; station: string; version: string; titles: number; blocks: number; collections: number;
  missing: string[]; moved: { from: string; to: string }[];
}
export interface BackupState {
  copies: { name: string; kind: "auto" | "before-restore"; created: number; bytes: number }[];
  can_restart: boolean;
  restored: { ok: boolean; at: number; error?: string; created?: number; missing?: string[] } | null;
}

export interface Guide {
  server_time: number;
  tz_offset_s: number;
  coverage_end: number | null;
  entries: Entry[];
  block_colors: Record<string, string>;
}

export interface Media {
  id: number;
  title: string;
  filename: string;
  kind: Kind;
  duration_s: number | null;
  year: number | null;
  series_id: number | null;
  series_title: string | null;
  season: number | null;
  episode: number | null;
  tags: string[];
  notes: string | null;
  enabled: boolean;
  available: boolean;
  hold_until: number | null;
  width: number | null;
  height: number | null;
  video_codec: string | null;
  audio_codec: string | null;
  probe_error: string | null;
  user_edited: boolean;
  fill_screen: number | null;
  added_at: number;
  last_aired: number | null;
  airings: number;
  next_scheduled: number | null;
  collections: number[];
  history?: { started_at: number; ended_at: number | null; status: string; detail: string | null }[];
}

export interface MediaPatch {
  fill_screen?: number | null;
  title?: string;
  kind?: Kind;
  year?: number | null;
  series_title?: string;
  season?: number | null;
  episode?: number | null;
  tags?: string[];
  notes?: string | null;
  enabled?: boolean;
  hold_days?: number;
  collection_ids?: number[];
}

export interface Series {
  id: number;
  title: string;
  order_mode: "sequential" | "shuffle";
  notes: string | null;
  episodes: number;
  total_s: number | null;
  cover_media_id: number | null;
}

export interface Collection {
  id: number;
  name: string;
  description: string | null;
  items: number;
}

export interface BlockFilters {
  collections: number[];
  series: number[];
  tags: string[];
  year_min: number | null;
  year_max: number | null;
}

export interface Block {
  id: number;
  name: string;
  days: number[];
  start_min: number;
  end_min: number;
  filters: BlockFilters;
  priority: number;
  color: string | null;
  enabled: boolean;
  start_date: string | null;
  end_date: string | null;
  notes: string | null;
  created_by?: string;
}

export type BlockIn = Omit<Block, "id" | "created_by">;

export type AiProvider = "claude" | "openai" | "other";
/** Which AI the director uses. source: chosen on the dashboard, or from the station's own config and environment. */
export interface AiState {
  connected: boolean; reason: string | null; enabled: boolean;
  provider: AiProvider; name: string; model: string; base_url: string | null;
  source: "dashboard" | "config"; has_key: boolean;
  models: Record<AiProvider, { id: string; name: string; note: string }[]>;
}

export interface DirectorStatus {
  available: boolean;
  reason: string | null;
  model: string;
  provider: AiProvider;
  effort: string;
  busy: boolean;
  busy_conversation: string | null;
  last_error: { ts: number; msg: string } | null;
}

export type DirectorItem =
  | { type: "user"; text: string; ts: number }
  | { type: "assistant"; text: string; ts: number }
  | { type: "action"; tool: string; summary: string; ok: boolean | null; pending: boolean; ts: number };

export interface DirectorConversation {
  conversation_id: string;
  items: DirectorItem[];
  tokens: { input: number; output: number; cache_read: number };
  busy: boolean;
}

export interface DirectorAction { tool: string; summary: string; ok: number; created_at: number; conversation_id: string }

/** The director's scheduled programming meetings, where it plans specials on its own. */
export interface MeetingsState {
  settings: { enabled: boolean; every_days: number; hour: number; last_run: number | null };
  cadences: number[];
  next_due: number | null;
  running: boolean;
  last_error: string | null;
  meetings: { conversation_id: string; started: number; memo: string | null; specials: string[] }[];
}

/** Whose copy airs of a title that's both on the station's drive and in Jellyfin. */
export type Duplicates = "jellyfin" | "station" | "both";

/** The running configuration. station, schedule and library can be changed; the rest is read-only. */
export interface StationSettings {
  version: string;
  station: { name: string; channel: number; tagline: string };
  library: {
    paths: string[]; missing: string[]; scan_on_start: boolean;   // missing: folders that can't be found now
    look_up_cast: boolean; cast: { done: number; found: number; total: number; error: string | null };   // from Wikipedia
  };
  schedule: {
    slot_minutes: number; horizon_hours: number; program_cooldown_hours: number;
    series_cooldown_hours: number; filler_cooldown_minutes: number;
    duplicates: Duplicates;
    sign_off: boolean; sign_off_min: number; sign_off_weekend_min: number; sign_on_min: number;   // minutes after midnight
  };
  playout: { backend: string; fullscreen: boolean; drift_tolerance_s: number; mpv_path: string };
  web: { host: string; port: number };
  storage: { data_dir: string; db_bytes: number };
}
/** A folder on the station's computer. path null: the list of drives and other starting places. */
export interface FolderListing { path: string | null; parent: string | null; videos: number; folders: { name: string; path: string }[] }
export interface JellyfinLibrary { id: string; name: string }
export type JellyfinState = { connected: false } | {
  connected: true; url: string; server_name: string; libraries: JellyfinLibrary[]; duplicates: number; titles: number;
  error: string | null; last_sync: number | null;
};
export type SettingsChange = { [S in "station" | "library" | "schedule"]?: Partial<StationSettings[S]> };

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  return answer<T>(await fetch(path, {
    method,
    cache: "no-store",
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  }));
}

async function upload<T>(path: string, file: File): Promise<T> {
  return answer<T>(await fetch(path, { method: "POST", headers: { "Content-Type": "application/zip" }, body: file }));
}

async function answer<T>(res: Response): Promise<T> {
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = (data as { detail?: unknown }).detail;
    const msg = typeof detail === "string" ? detail
      : Array.isArray(detail) ? detail.map((d) => d.msg).join("; ")
      : `HTTP ${res.status}`;
    throw new ApiError(res.status, msg);
  }
  return data as T;
}

const qs = (params: Record<string, string | number | null | undefined>) => {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== null && v !== undefined && v !== "") p.set(k, String(v));
  const s = p.toString();
  return s ? `?${s}` : "";
};

export type TidyRename = { id: number; folder: string; old: string; new: string; year_found: boolean; no_year: boolean };

export type ScanResult = {
  summary: string;
  counts?: { added: number; updated: number; unchanged: number; missing: number; failed: number; unreachable: string[] };
  scheduled: number;
  errors: string[];
};

export const api = {
  status: () => request<Status>("GET", "/api/status"),
  guide: (start: number, hours: number) => request<Guide>("GET", `/api/guide${qs({ start, hours })}`),
  settings: () => request<StationSettings>("GET", "/api/settings"),
  showNight: (what: "goodnight" | "pattern") => request<{ ok: boolean }>("POST", "/api/picture/night", { what }),
  startScan: () => request<Status["scan"]>("POST", "/api/library/scan/start"),
  welcome: (change: { done?: string; open?: false }) => request<{ welcome: Status["welcome"] }>("PUT", "/api/welcome", change),
  entry: (id: number) => request<Entry>("GET", `/api/schedule/entries/${id}`),
  backupUrl: "/api/backup",
  backups: () => request<BackupState>("GET", "/api/backups"),
  backupSummary: (name: string) => request<BackupSummary>("GET", `/api/backups/summary?name=${encodeURIComponent(name)}`),
  uploadBackup: (file: File) => upload<BackupSummary>("/api/backups/upload", file),
  restoreBackup: (name: string) => request<{ restarting: boolean }>("POST", "/api/backups/restore", { name }),
  updates: () => request<UpdateState>("GET", "/api/updates"),
  checkForUpdates: () => request<UpdateState>("POST", "/api/updates/check"),
  installUpdate: (version: string) => request<UpdateState>("POST", "/api/updates/install", { version }),
  folders: (path: string | null) => request<FolderListing>("GET", `/api/folders${path ? qs({ path }) : ""}`),
  jellyfin: () => request<JellyfinState>("GET", "/api/jellyfin"),
  connectJellyfin: (url: string, api_key: string) => request<JellyfinState>("PUT", "/api/jellyfin", { url, api_key }),
  disconnectJellyfin: () => request<JellyfinState>("DELETE", "/api/jellyfin"),
  jellyfinLibraries: () => request<JellyfinLibrary[]>("GET", "/api/jellyfin/libraries"),
  setJellyfinLibraries: (ids: string[]) => request<{ state: JellyfinState; summary: string }>("PUT", "/api/jellyfin/libraries", { ids }),
  saveSettings: (change: SettingsChange) => request<StationSettings>("PUT", "/api/settings", change),

  scan: () => request<ScanResult>("POST", "/api/library/scan"),
  regenerate: () => request<{ scheduled: number }>("POST", "/api/schedule/regenerate"),
  tidyPlan: () => request<{ renames: TidyRename[]; looked_up: boolean }>("POST", "/api/library/tidy/plan"),
  tidyApply: (renames: { id: number; new: string }[]) =>
    request<{ renamed: { id: number; name: string }[]; skipped: string[]; undo_file: string | null }>("POST", "/api/library/tidy/apply", { renames }),
  restartPlayer: () => request<{ ok: true }>("POST", "/api/playout/restart"),
  picture: () => request<PictureState>("GET", "/api/picture"),
  setProgramFill: (fill: number | null) => request<PictureState>("PUT", "/api/picture/program", { fill }),
  showTitleCard: (board: boolean) => request<{ ok: true }>("POST", "/api/picture/title-card", { board }),
  showSubtitles: () => request<{ ok: true }>("POST", "/api/picture/subtitles"),
  setPicture: (update: Partial<Picture>) => request<PictureState>("PUT", "/api/picture", update),

  override: (media_id: number, start_ts?: number) =>
    request<Entry>("POST", "/api/schedule/override", { media_id, start_ts: start_ts ?? null }),
  lockEntry: (id: number, locked: boolean) => request("POST", `/api/schedule/entries/${id}/lock`, { locked }),
  removeEntry: (id: number) => request<{ scheduled: number }>("DELETE", `/api/schedule/entries/${id}`),

  media: (params: { q?: string; kind?: string; series_id?: number | null; collection_id?: number | null;
                    status?: string; include_offline?: "true" | "false"; include_disabled?: "true" | "false"; sort?: string; limit?: number; offset?: number }) =>
    request<{ total: number; hidden_offline: number; hidden_disabled?: number; items: Media[] }>("GET", `/api/media${qs(params)}`),
  mediaItem: (id: number) => request<Media>("GET", `/api/media/${id}`),
  patchMedia: (id: number, patch: MediaPatch) => request<Media>("PATCH", `/api/media/${id}`, patch),
  resetMedia: (id: number) => request("POST", `/api/media/${id}/reset`),
  thumbUrl: (id: number) => `/api/media/${id}/thumb`,

  series: () => request<Series[]>("GET", "/api/series"),
  patchSeries: (id: number, patch: Partial<Pick<Series, "title" | "order_mode" | "notes">>) =>
    request("PATCH", `/api/series/${id}`, patch),

  collections: () => request<Collection[]>("GET", "/api/collections"),
  createCollection: (name: string, description?: string) =>
    request<{ id: number }>("POST", "/api/collections", { name, description }),
  updateCollection: (id: number, name: string, description?: string | null) =>
    request("PATCH", `/api/collections/${id}`, { name, description }),
  deleteCollection: (id: number) => request("DELETE", `/api/collections/${id}`),

  ai: () => request<AiState>("GET", "/api/director/ai"),
  connectAi: (body: { provider: AiProvider; model: string; api_key?: string; base_url?: string }) => request<AiState>("PUT", "/api/director/ai", body),
  disconnectAi: () => request<AiState>("DELETE", "/api/director/ai"),
  directorStatus: () => request<DirectorStatus>("GET", "/api/director/status"),
  directorSend: (text: string, conversation_id?: string | null) =>
    request<{ conversation_id: string }>("POST", "/api/director/messages", { text, conversation_id: conversation_id ?? null }),
  directorConversation: (id: string) => request<DirectorConversation>("GET", `/api/director/conversations/${id}`),
  directorConversations: () =>
    request<{ conversation_id: string; started: number; updated: number; first: string | null }[]>("GET", "/api/director/conversations"),
  directorActions: () => request<DirectorAction[]>("GET", "/api/director/actions"),
  meetings: () => request<MeetingsState>("GET", "/api/director/meetings"),
  setMeetings: (body: Partial<MeetingsState["settings"]>) => request<MeetingsState>("PUT", "/api/director/meetings", body),
  holdMeeting: () => request<{ conversation_id: string }>("POST", "/api/director/meetings/run"),

  blocks: () => request<Block[]>("GET", "/api/blocks"),
  createBlock: (b: BlockIn) => request<{ id: number }>("POST", "/api/blocks", b),
  updateBlock: (id: number, b: BlockIn) => request("PUT", `/api/blocks/${id}`, b),
  deleteBlock: (id: number) => request("DELETE", `/api/blocks/${id}`),
};
