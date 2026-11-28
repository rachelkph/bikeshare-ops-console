// Pure view-model helpers for the Operator tab: filtering by the count-strip
// state, picking a station's top alert, and display strings.

import type { Alert, State, Station } from "../api";
import { sortAlerts } from "../format";

/** Alerts whose kind equals `filter` (every alert when null). */
export function filterAlerts(alerts: Alert[], filter: State | null): Alert[] {
  return filter === null ? alerts : alerts.filter((a) => a.kind === filter);
}

/** Stations whose map state equals `filter` (every station when null). */
export function filterStations(stations: Station[], filter: State | null): Station[] {
  return filter === null ? stations : stations.filter((s) => s.state === filter);
}

/** The station's highest-ranked open alert, by the list's sort order. */
export function topAlertFor(alerts: Alert[], stationId: string): Alert | undefined {
  return sortAlerts(alerts.filter((a) => a.station_id === stationId))[0];
}

export function hasFeedStale(alerts: Alert[]): boolean {
  return alerts.some((a) => a.kind === "feed_stale");
}

/** How long an alert has been open: "open 12 min", "open 2 h 5 min". */
export function openFor(openedAt: string, now: string): string {
  const minutes = Math.floor((new Date(now).getTime() - new Date(openedAt).getTime()) / 60_000);
  if (minutes < 1) {
    return "open <1 min";
  }
  if (minutes < 60) {
    return `open ${minutes} min`;
  }
  return `open ${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

/**
 * Inline message for a failed acknowledge. `postAck` throws
 * `Error("POST … failed: <status>")`; a 409 means the alert closed
 * between render and click.
 */
export function ackErrorMessage(err: unknown): string {
  if (err instanceof Error && /failed: 409$/.test(err.message)) {
    return "This alert already closed.";
  }
  return "Couldn't acknowledge — try again.";
}

export const KIND_LABEL: Record<Alert["kind"], string> = {
  feed_stale: "feed stale",
  empty: "empty",
  full: "full",
  draining: "draining",
  stale: "stale",
};
