// Pure helpers for the Rider tab: the saved-station list (kept only in this
// browser's localStorage, never sent to the server), distances, nearby
// alternatives, first-visit examples, and the rider-facing status line.

import type { Station } from "../api";

export interface Saved {
  id: string;
  label: string;
  /** A first-visit example: shown, never stored, replaced by the first real save. */
  example?: boolean;
}

export interface Point {
  lat: number;
  lon: number;
}

export type RiderTone = "ok" | "warn" | "bad" | "off";

const STORAGE_KEY = "rider-saved";
/** At or below this many bikes (or open docks) a station counts as low. */
export const LOW_THRESHOLD = 2;

function isSaved(value: unknown): value is Saved {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const v = value as Record<string, unknown>;
  return typeof v.id === "string" && typeof v.label === "string";
}

/** The stored list, or null on a first visit (nothing stored, unreadable, or storage blocked). */
export function loadSaved(): Saved[] | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw === null) {
      return null;
    }
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) {
      return null;
    }
    return parsed.filter(isSaved).map(({ id, label }) => ({ id, label }));
  } catch {
    return null;
  }
}

/** Stores the rider's own stations; examples are never written. */
export function storeSaved(saved: Saved[]): void {
  const own = saved.filter((s) => !s.example).map(({ id, label }) => ({ id, label }));
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(own));
  } catch {
    // Storage unavailable (private mode, blocked site data, quota): the
    // list still works for this page view, it just isn't remembered.
  }
}

/** Great-circle (haversine) distance in meters. */
export function distanceM(a: Point, b: Point): number {
  const R = 6_371_000;
  const toRad = (deg: number) => (deg * Math.PI) / 180;
  const dLat = toRad(b.lat - a.lat);
  const dLon = toRad(b.lon - a.lon);
  const h =
    Math.sin(dLat / 2) ** 2 + Math.cos(toRad(a.lat)) * Math.cos(toRad(b.lat)) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}

const METERS_PER_MILE = 1609.344;
const FEET_PER_METER = 3.28084;

/** "328 ft" under a tenth of a mile, otherwise "1.3 mi". */
export function formatDistance(meters: number): string {
  const miles = meters / METERS_PER_MILE;
  if (miles < 0.1) {
    return `${Math.round(meters * FEET_PER_METER)} ft`;
  }
  return `${miles.toFixed(1)} mi`;
}

/** Up to `n` nearest working stations with more than LOW_THRESHOLD of what the rider needs. */
export function nearby(
  from: Station,
  all: Station[],
  need: "bikes" | "docks",
  n = 3,
): { station: Station; meters: number }[] {
  return all
    .filter((s) => s.station_id !== from.station_id && s.is_installed && s.is_renting)
    .filter((s) => (need === "bikes" ? s.bikes : s.docks) > LOW_THRESHOLD)
    .map((station) => ({ station, meters: distanceM(from, station) }))
    .sort((a, b) => a.meters - b.meters)
    .slice(0, n);
}

const EXAMPLE_POINTS: (Point & { label: string })[] = [
  { label: "Example · Union Square", lat: 40.7359, lon: -73.9906 },
  { label: "Example · Grand Central", lat: 40.7527, lon: -73.9772 },
  { label: "Example · Brooklyn Bridge Park", lat: 40.7003, lon: -73.9961 },
];

/** Real stations nearest three well-known spots, labeled as examples. */
export function exampleStations(all: Station[]): Saved[] {
  const installed = all.filter((s) => s.is_installed);
  return EXAMPLE_POINTS.flatMap((point) => {
    let best: Station | null = null;
    let bestM = Infinity;
    for (const s of installed) {
      const m = distanceM(point, s);
      if (m < bestM) {
        best = s;
        bestM = m;
      }
    }
    return best === null ? [] : [{ id: best.station_id, label: point.label, example: true }];
  });
}

/** What a rider needs to know, most urgent first. */
export function riderStatus(s: Station): { tone: RiderTone; text: string } {
  if (!s.is_installed || !s.is_renting) {
    return { tone: "off", text: "Not in service" };
  }
  if (s.bikes === 0) {
    return { tone: "bad", text: "No bikes right now" };
  }
  if (s.docks === 0) {
    return { tone: "bad", text: "No open docks" };
  }
  if (s.bikes <= LOW_THRESHOLD) {
    return { tone: "warn", text: "Low on bikes" };
  }
  if (s.docks <= LOW_THRESHOLD) {
    return { tone: "warn", text: "Few open docks" };
  }
  if (s.state === "draining") {
    return { tone: "warn", text: "Emptying fast" };
  }
  return { tone: "ok", text: "Looks good" };
}
