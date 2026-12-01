import { describe, expect, test } from "vitest";
import {
  buildFeatures,
  buildRingFeatures,
  circleColorExpression,
  circleRadiusExpression,
  circleSortKeyExpression,
  fallbackStyle,
  parseHexColor,
  ringImage,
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

test("buildRingFeatures places rings on known stations only, in order", () => {
  const stations = [
    makeStation({ station_id: "A1", lon: -73.97, lat: 40.73 }),
    makeStation({ station_id: "B2", lon: -73.99, lat: 40.75 }),
  ];
  const fc = buildRingFeatures(stations, [
    { stationId: "B2", kind: "docks" },
    { stationId: "Z9", kind: "bikes" },
    { stationId: "A1", kind: "bikes" },
  ]);
  expect(fc.features.map((f) => [f.properties, f.geometry.coordinates])).toEqual([
    [{ station_id: "B2", kind: "docks" }, [-73.99, 40.75]],
    [{ station_id: "A1", kind: "bikes" }, [-73.97, 40.73]],
  ]);
});

test("parseHexColor reads the hex tokens and falls back to grey", () => {
  expect(parseHexColor("#e5391f")).toEqual([229, 57, 31]);
  expect(parseHexColor(" #fff ")).toEqual([255, 255, 255]);
  expect(parseHexColor("gray")).toEqual([128, 128, 128]);
});

test("ringImage is a square, dashed ring in the given color with a clear middle", () => {
  const img = ringImage("#e5391f");
  expect(img.width).toBe(img.height);
  expect(img.data).toHaveLength(img.width * img.height * 4);
  const alphaAt = (x: number, y: number) => img.data[(y * img.width + x) * 4 + 3];
  const c = img.width / 2;
  // The middle (where the station dot shows through) is transparent.
  expect(alphaAt(c, c)).toBe(0);
  // Around the ring's mid-radius, some pixels are drawn and some are gaps.
  const mid = (14 + 1.25) * 2;
  const alphas = Array.from({ length: 360 }, (_, deg) => {
    const a = (deg * Math.PI) / 180;
    return alphaAt(Math.floor(c + mid * Math.cos(a)), Math.floor(c + mid * Math.sin(a)));
  });
  expect(alphas.some((a) => a === 255)).toBe(true);
  expect(alphas.some((a) => a === 0)).toBe(true);
  // Drawn pixels carry the color.
  const drawn = img.data.findIndex((v, i) => i % 4 === 3 && v === 255);
  expect([...img.data.slice(drawn - 3, drawn)]).toEqual([229, 57, 31]);
});
