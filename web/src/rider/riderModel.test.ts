import { afterEach, describe, expect, test, vi } from "vitest";
import { makeStation } from "../test/fixtures";
import {
  LOW_THRESHOLD,
  distanceM,
  exampleStations,
  formatDistance,
  loadSaved,
  nearby,
  riderStatus,
  storeSaved,
} from "./riderModel";

afterEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("riderStatus", () => {
  test.each([
    ["uninstalled", { is_installed: false, bikes: 0 }, "off", "Not in service"],
    ["not renting", { is_renting: false, docks: 0 }, "off", "Not in service"],
    ["no bikes beats no docks", { bikes: 0, docks: 0 }, "bad", "No bikes right now"],
    ["no docks", { bikes: 19, docks: 0 }, "bad", "No open docks"],
    ["low bikes beats few docks", { bikes: 2, docks: 1 }, "warn", "Low on bikes"],
    ["few docks", { bikes: 18, docks: 2 }, "warn", "Few open docks"],
    ["low beats draining", { bikes: 1, docks: 10, state: "draining" }, "warn", "Low on bikes"],
    ["draining", { bikes: 8, docks: 10, state: "draining" }, "warn", "Emptying fast"],
    ["healthy", { bikes: 8, docks: 10 }, "ok", "Looks good"],
    ["just above the threshold", { bikes: 3, docks: 3 }, "ok", "Looks good"],
  ] as const)("%s", (_name, overrides, tone, text) => {
    expect(riderStatus(makeStation(overrides))).toEqual({ tone, text });
  });

  test("the low threshold is 2", () => {
    expect(LOW_THRESHOLD).toBe(2);
  });
});

describe("distance", () => {
  test("haversine meters between two points", () => {
    // One thousandth of a degree of latitude is ~111 m.
    const m = distanceM({ lat: 40.73, lon: -73.97 }, { lat: 40.731, lon: -73.97 });
    expect(m).toBeGreaterThan(110);
    expect(m).toBeLessThan(112);
  });

  test("under 0.1 mi reads in feet, otherwise miles to 0.1", () => {
    expect(formatDistance(100)).toBe("328 ft");
    expect(formatDistance(160)).toBe("525 ft");
    expect(formatDistance(161)).toBe("0.1 mi");
    expect(formatDistance(1609.344 * 1.26)).toBe("1.3 mi");
  });
});

describe("nearby", () => {
  const from = makeStation({ station_id: "HOME", lat: 40.73, lon: -73.97, bikes: 0 });
  const near = makeStation({ station_id: "NEAR", lat: 40.731, lon: -73.97, bikes: 5 });
  const mid = makeStation({ station_id: "MID", lat: 40.733, lon: -73.97, bikes: 9, docks: 1 });
  const far = makeStation({ station_id: "FAR", lat: 40.74, lon: -73.97, bikes: 4 });
  const farther = makeStation({ station_id: "FARTHER", lat: 40.75, lon: -73.97, bikes: 4 });
  const fewBikes = makeStation({ station_id: "FEW", lat: 40.7301, lon: -73.97, bikes: 2 });
  const off = makeStation({ station_id: "OFF", lat: 40.7302, lon: -73.97, is_installed: false });
  const closed = makeStation({ station_id: "CLOSED", lat: 40.7303, lon: -73.97, is_renting: false });
  const all = [farther, far, from, fewBikes, off, closed, mid, near];

  test("nearest first, at most three, with distances", () => {
    const result = nearby(from, all, "bikes");
    expect(result.map((r) => r.station.station_id)).toEqual(["NEAR", "MID", "FAR"]);
    expect(result[0].meters).toBeCloseTo(distanceM(from, near));
  });

  test("excludes itself, uninstalled, not renting, and stations at or under the threshold", () => {
    const ids = nearby(from, all, "bikes", 10).map((r) => r.station.station_id);
    expect(ids).toEqual(["NEAR", "MID", "FAR", "FARTHER"]);
  });

  test("filters on docks when the rider needs a dock", () => {
    const ids = nearby(from, all, "docks", 10).map((r) => r.station.station_id);
    expect(ids).not.toContain("MID");
    expect(ids).toContain("NEAR");
  });
});

describe("exampleStations", () => {
  test("picks the nearest installed station to each landmark, labeled as examples", () => {
    const stations = [
      makeStation({ station_id: "US", lat: 40.736, lon: -73.9905 }),
      makeStation({ station_id: "US-OFF", lat: 40.7359, lon: -73.9906, is_installed: false }),
      makeStation({ station_id: "GC", lat: 40.7525, lon: -73.977 }),
      makeStation({ station_id: "BBP", lat: 40.7, lon: -73.996 }),
    ];
    expect(exampleStations(stations)).toEqual([
      { id: "US", label: "Example · Union Square", example: true },
      { id: "GC", label: "Example · Grand Central", example: true },
      { id: "BBP", label: "Example · Brooklyn Bridge Park", example: true },
    ]);
  });

  test("no stations, no examples", () => {
    expect(exampleStations([])).toEqual([]);
  });
});

describe("saved stations storage", () => {
  test("nothing stored reads as null (a first visit)", () => {
    expect(loadSaved()).toBeNull();
  });

  test("round-trips under rider-saved, never storing examples", () => {
    storeSaved([
      { id: "A1", label: "Home" },
      { id: "B2", label: "Example · Union Square", example: true },
    ]);
    expect(JSON.parse(localStorage.getItem("rider-saved")!)).toEqual([{ id: "A1", label: "Home" }]);
    expect(loadSaved()).toEqual([{ id: "A1", label: "Home" }]);
  });

  test("an emptied list is remembered as empty, not as a first visit", () => {
    storeSaved([]);
    expect(loadSaved()).toEqual([]);
  });

  test("garbage in storage reads as a first visit", () => {
    localStorage.setItem("rider-saved", "{not json");
    expect(loadSaved()).toBeNull();
    localStorage.setItem("rider-saved", JSON.stringify({ id: "A1" }));
    expect(loadSaved()).toBeNull();
  });

  test("drops malformed entries", () => {
    localStorage.setItem(
      "rider-saved",
      JSON.stringify([{ id: "A1", label: "Home" }, { id: 5 }, null, "x", { id: "B2" }]),
    );
    expect(loadSaved()).toEqual([{ id: "A1", label: "Home" }]);
  });

  test("saving works when storage throws", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("QuotaExceededError");
    });
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("SecurityError");
    });
    expect(() => storeSaved([{ id: "A1", label: "Home" }])).not.toThrow();
    expect(loadSaved()).toBeNull();
  });
});
