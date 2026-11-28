import { describe, expect, test } from "vitest";
import { ago, countByState, sortAlerts } from "./format";
import type { Alert, Station } from "./api";

describe("ago", () => {
  const now = "2026-11-28T12:00:00.000Z";

  test("just now for under a minute", () => {
    expect(ago("2026-11-28T11:59:30.000Z", now)).toBe("just now");
  });

  test("formats minutes", () => {
    expect(ago("2026-11-28T11:57:00.000Z", now)).toBe("3 min ago");
  });

  test("formats hours", () => {
    expect(ago("2026-11-28T10:00:00.000Z", now)).toBe("2 h ago");
  });

  test("null returns a dash", () => {
    expect(ago(null, now)).toBe("—");
  });
});

function makeAlert(overrides: Partial<Alert>): Alert {
  return {
    id: 1,
    station_id: "A1",
    name: "Station A",
    kind: "empty",
    severity: 3,
    opened_at: "2026-11-28T11:00:00.000Z",
    acknowledged_at: null,
    note: null,
    reason: "0 bikes for 10 min while renting",
    ...overrides,
  };
}

describe("sortAlerts", () => {
  test("severity desc then openedAt asc", () => {
    const low = makeAlert({ id: 1, severity: 1, opened_at: "2026-11-28T11:00:00.000Z" });
    const highLate = makeAlert({ id: 2, severity: 4, opened_at: "2026-11-28T11:05:00.000Z" });
    const highEarly = makeAlert({ id: 3, severity: 4, opened_at: "2026-11-28T11:01:00.000Z" });
    const mid = makeAlert({ id: 4, severity: 3, opened_at: "2026-11-28T10:00:00.000Z" });

    const sorted = sortAlerts([low, highLate, highEarly, mid]);

    expect(sorted.map((a) => a.id)).toEqual([3, 2, 4, 1]);
  });
});

function makeStation(overrides: Partial<Station>): Station {
  return {
    station_id: "A1",
    name: "Station A",
    lat: 0,
    lon: 0,
    capacity: 10,
    bikes: 5,
    ebikes: 0,
    docks: 5,
    is_installed: true,
    is_renting: true,
    is_returning: true,
    last_reported: "2026-11-28T11:59:00.000Z",
    state: "ok",
    ...overrides,
  };
}

describe("countByState", () => {
  test("counts every state including ok and inactive", () => {
    const stations = [
      makeStation({ station_id: "1", state: "ok" }),
      makeStation({ station_id: "2", state: "ok" }),
      makeStation({ station_id: "3", state: "empty" }),
      makeStation({ station_id: "4", state: "full" }),
      makeStation({ station_id: "5", state: "draining" }),
      makeStation({ station_id: "6", state: "stale" }),
      makeStation({ station_id: "7", state: "inactive" }),
    ];

    expect(countByState(stations)).toEqual({
      ok: 2,
      empty: 1,
      full: 1,
      draining: 1,
      stale: 1,
      inactive: 1,
    });
  });

  test("includes zero counts for states with no stations", () => {
    expect(countByState([])).toEqual({
      ok: 0,
      empty: 0,
      full: 0,
      draining: 0,
      stale: 0,
      inactive: 0,
    });
  });
});
