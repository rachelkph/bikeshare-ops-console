// Pure helpers for the Planner tab: grouping the forecast and formatting
// the track record's numbers.

import type { ForecastItem } from "../api";

/** Splits the forecast by kind, keeping the API's order within each group. */
export function groupForecast(items: ForecastItem[]): {
  bikes: ForecastItem[];
  docks: ForecastItem[];
} {
  return {
    bikes: items.filter((i) => i.kind === "bikes"),
    docks: items.filter((i) => i.kind === "docks"),
  };
}

/** A 0–1 rate as a whole percent: 0.812 -> "81%". */
export function formatPercent(x: number): string {
  return `${Math.round(x * 100)}%`;
}

/** An ISO instant as local "h:mm" (12-hour, no leading zero): "2026-11-28T11:57Z" -> "6:57" in New York. */
export function clockTime(iso: string): string {
  const d = new Date(iso);
  const hour = d.getHours() % 12 || 12;
  return `${hour}:${String(d.getMinutes()).padStart(2, "0")}`;
}

export function formatCount(n: number): string {
  return n.toLocaleString("en-US");
}

/**
 * A "YYYY-MM-DD" calendar date as a Date at local midnight. `new Date(iso)`
 * would read it as UTC midnight, which is the previous day west of UTC.
 */
function calendarDate(isoDate: string): Date {
  const [y, m, d] = isoDate.split("-").map(Number);
  return new Date(y, m - 1, d);
}

/** "2026-11-30" -> "M". */
export function weekdayInitial(isoDate: string): string {
  return calendarDate(isoDate).toLocaleDateString("en-US", { weekday: "narrow" });
}

/** "2026-11-30" -> "Mon Nov 30". */
export function dayLabel(isoDate: string): string {
  const date = calendarDate(isoDate);
  const weekday = date.toLocaleDateString("en-US", { weekday: "short" });
  const monthDay = date.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  return `${weekday} ${monthDay}`;
}

/** The last `n` entries (the most recent days, since the API sends them oldest first). */
export function lastDays<T>(days: T[], n: number): T[] {
  return days.slice(Math.max(0, days.length - n));
}
