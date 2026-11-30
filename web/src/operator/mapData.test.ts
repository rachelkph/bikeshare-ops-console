import { describe, expect, test } from "vitest";
import {
  buildFeatures,
  circleColorExpression,
  circleRadiusExpression,
  circleSortKeyExpression,
  fallbackStyle,
} from "./mapData";
import { makeStation } from "../test/fixtures";

describe("buildFeatures", () => {
  test("one point per station with state and selection, alerting stations drawn last", () => {
    const fc = buildFeatures(
      [
        makeStation({ station_id: "E", state: "empty", lon: -73.9, lat: 40.7 }),
        makeStation({ station_id: "O", state: "ok", lon: -74.0, lat: 40.8 }),
        makeStation({ station_id: "I", state: "inactive" }),
      ],
      "E",
    );
    expect(fc.type).toBe("FeatureCollection");
    expect(fc.features.map((f) => f.properties.station_id)).toEqual(["O", "I", "E"]);
    const empty = fc.features[2];
    expect(empty.geometry).toEqual({ type: "Point", coordinates: [-73.9, 40.7] });
    expect(empty.properties).toEqual({ station_id: "E", state: "empty", selected: true });
    expect(fc.features[0].properties.selected).toBe(false);
  });
});

test("circleColorExpression maps every state to its token color", () => {
  const colors = {
    ok: "g",
    empty: "r",
    full: "a",
    draining: "o",
    stale: "s",
    inactive: "i",
  };
  const expr = circleColorExpression(colors);
  expect(expr[0]).toBe("match");
  expect(expr).toEqual([
    "match",
    ["get", "state"],
    "empty", "r",
    "full", "a",
    "draining", "o",
    "stale", "s",
    "ok", "g",
    "inactive", "i",
    "i",
  ]);
});

test("radius expression scales with zoom", () => {
  // Inactive dots shrink to specks when zoomed out; in-service dots stay legible.
  expect(circleRadiusExpression()).toEqual([
    "interpolate",
    ["linear"],
    ["zoom"],
    10,
    ["match", ["get", "state"], "inactive", 1.6, 4.5],
    14,
    ["match", ["get", "state"], "inactive", 4, 9],
  ]);
});

test("healthy stations are full size and draw beneath alerting ones", () => {
  const radius = JSON.stringify(circleRadiusExpression());
  expect(radius).not.toContain('"ok"');
  expect(circleSortKeyExpression()).toEqual(["match", ["get", "state"], ["ok", "inactive"], 0, 1]);
});

test("fallbackStyle is a blank style with a solid background", () => {
  expect(fallbackStyle("#eee")).toEqual({
    version: 8,
    sources: {},
    layers: [{ id: "bg", type: "background", paint: { "background-color": "#eee" } }],
  });
});
