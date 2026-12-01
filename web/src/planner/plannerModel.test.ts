import { expect, test } from "vitest";
import type { ForecastItem } from "../api";
import { formatPercent, groupForecast, lastDays, weekdayInitial } from "./plannerModel";

function item(station_id: string, kind: "bikes" | "docks"): ForecastItem {
  return {
    station_id,
    name: station_id,
    lat: 40.73,
    lon: -73.97,
    kind,
    probability: 0.5,
    eta_minutes: 10,
    reason: "",
    bikes: 3,
    docks: 12,
  };
}

test("groups by kind in API order", () => {
  const items = [item("A", "bikes"), item("B", "bikes"), item("C", "docks"), item("D", "docks")];
  // A docks item between bikes items still lands in docks, order kept within each group.
  const mixed = [items[0], items[2], items[1], items[3]];
  expect(groupForecast(mixed)).toEqual({
    bikes: [items[0], items[1]],
    docks: [items[2], items[3]],
  });
  expect(groupForecast([])).toEqual({ bikes: [], docks: [] });
});

test("formats percent", () => {
  expect(formatPercent(0.812)).toBe("81%");
  expect(formatPercent(0.815)).toBe("82%");
  expect(formatPercent(0)).toBe("0%");
  expect(formatPercent(1)).toBe("100%");
});

test("weekday initial reads the calendar date, not a UTC instant", () => {
  // 2026-11-30 is a Monday wherever the test runs.
  expect(weekdayInitial("2026-11-30")).toBe("M");
  expect(weekdayInitial("2026-12-05")).toBe("S");
});

test("lastDays keeps the most recent n entries", () => {
  expect(lastDays([1, 2, 3, 4, 5, 6, 7, 8], 7)).toEqual([2, 3, 4, 5, 6, 7, 8]);
  expect(lastDays([1, 2], 7)).toEqual([1, 2]);
});
