// TS types and fetch helpers for the opsconsole REST API.
//
// Shapes mirror "API shapes" and "States and severity" in
// docs/superpowers/plans/2026-11-28-phase-1a-operator-console.md exactly
// (snake_case field names, no renaming layer).

export type State = "ok" | "empty" | "full" | "draining" | "stale" | "inactive";

export type AlertKind = "feed_stale" | "empty" | "full" | "draining" | "stale";

export interface Station {
  station_id: string;
  name: string;
  lat: number;
  lon: number;
  capacity: number;
  bikes: number;
  ebikes: number;
  docks: number;
  is_installed: boolean;
  is_renting: boolean;
  is_returning: boolean;
  last_reported: string | null;
  state: State;
}

export interface Alert {
  id: number;
  station_id: string | null;
  name: string | null;
  kind: AlertKind;
  severity: number;
  opened_at: string;
  acknowledged_at: string | null;
  note: string | null;
  reason: string;
}

export interface LiveSnapshot {
  polled_at: string | null;
  feed_last_updated: string | null;
  stations: Station[];
  stale_after_minutes: number;
  exceptions: Alert[];
}

export interface PollMessage {
  type: "poll";
  polled_at: string | null;
  feed_last_updated: string | null;
  stations: Station[];
  /** Server's threshold: warn when polled_at is older than this. */
  stale_after_minutes: number;
  exceptions: Alert[];
}

export interface AckMessage {
  type: "ack";
  exception: Alert;
}

export interface HistoryPoint {
  t: string;
  bikes: number;
  docks: number;
}

export interface History {
  station_id: string;
  points: HistoryPoint[];
}

export type ForecastKind = "bikes" | "docks";

/** One run-out warning from `/api/forecast`: this station will likely hit 0 of `kind`. */
export interface ForecastItem {
  station_id: string;
  name: string;
  lat: number;
  lon: number;
  kind: ForecastKind;
  /** 0–1 chance it runs out within the next 30 minutes. */
  probability: number;
  /** Rough minutes to run out at the usual rate, 5–30; 30 means "not sooner than the horizon". */
  eta_minutes: number;
  reason: string;
  /** Current counts; null if the station has no latest snapshot. */
  bikes: number | null;
  docks: number | null;
}

/** `/api/forecast`. Items come ordered: bikes first, then riskiest, then station name. */
export interface ForecastResponse {
  /** "unavailable": the latest poll's prediction didn't happen (not "nothing at risk"). */
  status: "ok" | "no_profile" | "unavailable";
  made_at: string | null;
  threshold: number | null;
  items: ForecastItem[];
}

export interface TrackRecordDay {
  /** A calendar date in America/New_York, "YYYY-MM-DD". */
  date: string;
  hit_rate: number | null;
  checked: number;
}

/** `/api/forecast/track-record`. With `source: "none"` every number is null. */
export interface TrackRecord {
  source: "live" | "backtest" | "none";
  label: string;
  hit_rate: number | null;
  miss_rate: number | null;
  checked: number | null;
  unscored: number | null;
  events_unscored: number | null;
  daily: TrackRecordDay[];
  threshold: number | null;
  /** When the server last computed this (it refreshes after every scoring run). */
  computed_at?: string;
}

// Stripped of any trailing slash(es): every call below joins this with a
// path that already starts with "/", so an unstripped "https://host/"
// would produce "https://host//api/...".
const BASE_URL: string = ((import.meta.env.VITE_API_BASE as string | undefined) ?? "").replace(
  /\/+$/,
  "",
);

/** Thrown for any non-2xx response; callers branch on `status`, not on message text. */
export class HttpError extends Error {
  status: number;

  constructor(status: number, detail?: string) {
    super(detail ?? `HTTP ${status}`);
    this.name = "HttpError";
    this.status = status;
  }
}

/** The server's `{"detail": "..."}` body, when the response has one. */
async function readDetail(res: Response): Promise<string | undefined> {
  try {
    const body: unknown = await res.json();
    const detail = (body as { detail?: unknown } | null)?.detail;
    return typeof detail === "string" ? detail : undefined;
  } catch {
    return undefined;
  }
}

async function getJson<T>(path: string): Promise<T> {
  const res = await fetch(`${BASE_URL}${path}`);
  if (!res.ok) {
    throw new HttpError(res.status, await readDetail(res));
  }
  return (await res.json()) as T;
}

export async function getLive(): Promise<{
  polled_at: string | null;
  feed_last_updated: string | null;
  stations: Station[];
  stale_after_minutes: number;
}> {
  return getJson("/api/stations/live");
}

export async function getAlerts(): Promise<{ exceptions: Alert[] }> {
  return getJson("/api/exceptions?status=open");
}

export async function getHistory(stationId: string, hours = 6): Promise<History> {
  return getJson(
    `/api/stations/${encodeURIComponent(stationId)}/history?hours=${hours}`,
  );
}

export async function getForecast(): Promise<ForecastResponse> {
  return getJson("/api/forecast");
}

export async function getTrackRecord(): Promise<TrackRecord> {
  return getJson("/api/forecast/track-record");
}

/** Requires an admin bearer token; the server 401s ("Admin sign-in required") without one. */
export async function postAck(id: number, note: string, token: string): Promise<Alert> {
  const res = await fetch(`${BASE_URL}/api/exceptions/${id}/ack`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify({ note }),
  });
  if (!res.ok) {
    throw new HttpError(res.status, await readDetail(res));
  }
  return (await res.json()) as Alert;
}

export async function login(password: string): Promise<{ token: string; expires_at: string }> {
  const res = await fetch(`${BASE_URL}/api/admin/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password }),
  });
  if (!res.ok) {
    throw new HttpError(res.status, await readDetail(res));
  }
  return (await res.json()) as { token: string; expires_at: string };
}

/** Whether `token` is still accepted by the server (no exceptions thrown for a plain 401). */
export async function checkToken(token: string): Promise<boolean> {
  const res = await fetch(`${BASE_URL}/api/admin/check`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return res.ok;
}
