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

const BASE_URL: string = (import.meta.env.VITE_API_BASE as string | undefined) ?? "";

async function getJson<T>(path: string): Promise<T> {
  const res = await fetch(`${BASE_URL}${path}`);
  if (!res.ok) {
    throw new Error(`GET ${path} failed: ${res.status}`);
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

export async function postAck(id: number, note: string): Promise<Alert> {
  const res = await fetch(`${BASE_URL}/api/exceptions/${id}/ack`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ note }),
  });
  if (!res.ok) {
    throw new Error(`POST /api/exceptions/${id}/ack failed: ${res.status}`);
  }
  return (await res.json()) as Alert;
}
