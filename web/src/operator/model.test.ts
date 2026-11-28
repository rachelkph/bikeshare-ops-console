import { describe, expect, test } from "vitest";
import { ackErrorMessage, filterAlerts, filterStations, hasFeedStale, openFor, topAlertFor } from "./model";
import { NOW, makeAlert, makeStation } from "../test/fixtures";

describe("filterAlerts / filterStations", () => {
  const alerts = [
    makeAlert({ id: 1, kind: "empty" }),
    makeAlert({ id: 2, kind: "full" }),
    makeAlert({ id: 3, kind: "feed_stale", station_id: null, name: null, severity: 4 }),
  ];
  const stations = [
    makeStation({ station_id: "1", state: "ok" }),
    makeStation({ station_id: "2", state: "empty" }),
    makeStation({ station_id: "3", state: "inactive" }),
  ];

  test("null filter keeps everything", () => {
    expect(filterAlerts(alerts, null)).toEqual(alerts);
    expect(filterStations(stations, null)).toEqual(stations);
  });

  test("a state filter keeps alerts of that kind and stations in that state", () => {
    expect(filterAlerts(alerts, "empty").map((a) => a.id)).toEqual([1]);
    expect(filterStations(stations, "inactive").map((s) => s.station_id)).toEqual(["3"]);
  });

  test("ok and inactive filters match no alerts", () => {
    expect(filterAlerts(alerts, "ok")).toEqual([]);
    expect(filterAlerts(alerts, "inactive")).toEqual([]);
  });
});

test("topAlertFor picks the station's highest-severity alert", () => {
  const alerts = [
    makeAlert({ id: 1, station_id: "A1", kind: "stale", severity: 1 }),
    makeAlert({ id: 2, station_id: "A1", kind: "empty", severity: 3 }),
    makeAlert({ id: 3, station_id: "B2", kind: "full", severity: 3 }),
  ];
  expect(topAlertFor(alerts, "A1")?.id).toBe(2);
  expect(topAlertFor(alerts, "Z9")).toBeUndefined();
});

test("hasFeedStale", () => {
  expect(hasFeedStale([makeAlert()])).toBe(false);
  expect(hasFeedStale([makeAlert({ kind: "feed_stale", station_id: null })])).toBe(true);
});

describe("openFor", () => {
  test("minutes", () => {
    expect(openFor("2026-11-28T11:48:00.000Z", NOW)).toBe("open 12 min");
  });
  test("under a minute", () => {
    expect(openFor("2026-11-28T11:59:40.000Z", NOW)).toBe("open <1 min");
  });
  test("hours and minutes", () => {
    expect(openFor("2026-11-28T09:55:00.000Z", NOW)).toBe("open 2 h 5 min");
  });
});

test("ackErrorMessage distinguishes 409 from other failures", () => {
  expect(ackErrorMessage(new Error("POST /api/exceptions/7/ack failed: 409"))).toBe(
    "This alert already closed.",
  );
  expect(ackErrorMessage(new Error("POST /api/exceptions/7/ack failed: 500"))).toBe(
    "Couldn't acknowledge — try again.",
  );
  expect(ackErrorMessage(new TypeError("Failed to fetch"))).toBe(
    "Couldn't acknowledge — try again.",
  );
});
