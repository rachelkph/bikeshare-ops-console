// Display formatting: relative time, alert sort order, and state counts.
//
// Sort/severity rules mirror "States and severity" in
// docs/superpowers/plans/2026-11-28-phase-1a-operator-console.md: the list
// sorts by severity desc, then opened_at asc.

import type { Alert, State, Station } from "./api";

const MINUTE_MS = 60 * 1000;
const HOUR_MS = 60 * MINUTE_MS;

/** Relative time from `iso` to `now` (both ISO 8601 strings), or "—" if `iso` is null. */
export function ago(iso: string | null, now: string): string {
  if (iso === null) {
    return "—";
  }
  const diffMs = new Date(now).getTime() - new Date(iso).getTime();
  if (diffMs < MINUTE_MS) {
    return "just now";
  }
  if (diffMs < HOUR_MS) {
    return `${Math.floor(diffMs / MINUTE_MS)} min ago`;
  }
  return `${Math.floor(diffMs / HOUR_MS)} h ago`;
}

/** Alerts sorted severity desc, then opened_at asc (ties broken by id for stability). */
export function sortAlerts(alerts: Alert[]): Alert[] {
  return [...alerts].sort((a, b) => {
    if (a.severity !== b.severity) {
      return b.severity - a.severity;
    }
    const aOpened = new Date(a.opened_at).getTime();
    const bOpened = new Date(b.opened_at).getTime();
    if (aOpened !== bOpened) {
      return aOpened - bOpened;
    }
    return a.id - b.id;
  });
}

const ALL_STATES: State[] = ["ok", "empty", "full", "draining", "stale", "inactive"];

/** Count of stations per state, with every state present even when zero. */
export function countByState(stations: Station[]): Record<State, number> {
  const counts = Object.fromEntries(ALL_STATES.map((s) => [s, 0])) as Record<State, number>;
  for (const station of stations) {
    counts[station.state] += 1;
  }
  return counts;
}
