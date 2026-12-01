// Pure helpers for the station map: GeoJSON features, MapLibre paint
// expressions, and reading the color tokens defined once in index.css.

import type { ExpressionSpecification, StyleSpecification } from "maplibre-gl";
import type { State, Station } from "../api";

export interface StationFeature {
  type: "Feature";
  geometry: { type: "Point"; coordinates: [number, number] };
  properties: { station_id: string; state: State; selected: boolean };
}

export interface StationFeatureCollection {
  type: "FeatureCollection";
  features: StationFeature[];
}

const QUIET: ReadonlySet<State> = new Set<State>(["ok", "inactive"]);

/**
 * One point per station. Quiet stations (ok/inactive) come first so the
 * alerting dots draw on top of them.
 */
export function buildFeatures(
  stations: Station[],
  selectedStationId: string | null,
): StationFeatureCollection {
  const quiet = stations.filter((s) => QUIET.has(s.state));
  const loud = stations.filter((s) => !QUIET.has(s.state));
  return {
    type: "FeatureCollection",
    features: [...quiet, ...loud].map((s) => ({
      type: "Feature",
      geometry: { type: "Point", coordinates: [s.lon, s.lat] },
      properties: {
        station_id: s.station_id,
        state: s.state,
        selected: s.station_id === selectedStationId,
      },
    })),
  };
}

export type StateColors = Record<State, string>;

const COLOR_ORDER: State[] = ["empty", "full", "draining", "stale", "ok", "inactive"];

export function circleColorExpression(colors: StateColors): ExpressionSpecification {
  const pairs = COLOR_ORDER.flatMap((s) => [s, colors[s]]);
  return ["match", ["get", "state"], ...pairs, colors.inactive] as unknown as ExpressionSpecification;
}

/**
 * Dot size by zoom. Zoomed out, quiet stations shrink to specks so the
 * alerting ones stand out; zoomed in, both grow to tap-friendly sizes.
 */
export function circleRadiusExpression(): ExpressionSpecification {
  const bySize = (quiet: number, loud: number) => [
    "match",
    ["get", "state"],
    "inactive",
    quiet,
    loud,
  ];
  return [
    "interpolate",
    ["linear"],
    ["zoom"],
    10,
    bySize(1.6, 4.5),
    14,
    bySize(4, 9),
  ] as unknown as ExpressionSpecification;
}

/** Healthy and inactive stations draw underneath the ones that need attention. */
export function circleSortKeyExpression(): ExpressionSpecification {
  return ["match", ["get", "state"], ["ok", "inactive"], 0, 1] as unknown as ExpressionSpecification;
}

export function fallbackStyle(background: string): StyleSpecification {
  return {
    version: 8,
    sources: {},
    layers: [{ id: "bg", type: "background", paint: { "background-color": background } }],
  };
}

/** Reads a CSS custom property from :root; "gray" if unset (e.g. under jsdom). */
export function readToken(name: string): string {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value === "" ? "gray" : value;
}

export function readStateColors(): StateColors {
  return Object.fromEntries(
    COLOR_ORDER.map((s) => [s, readToken(`--color-${s}`)]),
  ) as StateColors;
}

// ---- Forecast rings (Planner): a dashed ring around a station likely to run out ----

export type RingKind = "bikes" | "docks";

export interface Ring {
  stationId: string;
  kind: RingKind;
}

export interface RingFeatureCollection {
  type: "FeatureCollection";
  features: {
    type: "Feature";
    geometry: { type: "Point"; coordinates: [number, number] };
    properties: { station_id: string; kind: RingKind };
  }[];
}

/** One point per ring whose station is on the map; rings for unknown stations are skipped. */
export function buildRingFeatures(stations: Station[], rings: Ring[]): RingFeatureCollection {
  const byId = new Map(stations.map((s) => [s.station_id, s]));
  return {
    type: "FeatureCollection",
    features: rings.flatMap((ring) => {
      const s = byId.get(ring.stationId);
      return s === undefined
        ? []
        : [
            {
              type: "Feature" as const,
              geometry: { type: "Point" as const, coordinates: [s.lon, s.lat] as [number, number] },
              properties: { station_id: ring.stationId, kind: ring.kind },
            },
          ];
    }),
  };
}

export const RING_IMAGE_PREFIX = "forecast-ring-";
export const RING_PIXEL_RATIO = 2;
// In CSS px at zoom 14, where a station dot has radius 9: the ring's inner
// edge sits 5 px outside the dot and its stroke is 2.5 px wide.
const RING_INNER = 14;
const RING_STROKE = 2.5;
const RING_DASHES = 10;
const RING_DASH_ON = 0.6; // share of each dash period that is drawn
const RING_SUPERSAMPLE = 4;

/** "#e5391f" or "#e53" -> [229, 57, 31]; anything else (e.g. "gray" under jsdom) -> mid grey. */
export function parseHexColor(color: string): [number, number, number] {
  const hex = color.trim().replace(/^#/, "");
  const full =
    hex.length === 3
      ? hex
          .split("")
          .map((c) => c + c)
          .join("")
      : hex;
  if (!/^[0-9a-f]{6}$/i.test(full)) {
    return [128, 128, 128];
  }
  return [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16)) as [number, number, number];
}

/**
 * A dashed ring as raw RGBA pixels for `map.addImage` (MapLibre circle
 * strokes can't dash). Drawn at RING_PIXEL_RATIO with each pixel's alpha set
 * from supersampled coverage, so edges stay smooth without a canvas.
 */
export function ringImage(color: string): { width: number; height: number; data: Uint8Array } {
  const [r, g, b] = parseHexColor(color);
  const scale = RING_PIXEL_RATIO;
  const inner = RING_INNER * scale;
  const outer = (RING_INNER + RING_STROKE) * scale;
  const size = Math.ceil(outer + scale) * 2;
  const center = size / 2;
  const data = new Uint8Array(size * size * 4);
  const step = 1 / RING_SUPERSAMPLE;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      let covered = 0;
      for (let sy = step / 2; sy < 1; sy += step) {
        for (let sx = step / 2; sx < 1; sx += step) {
          const dx = x + sx - center;
          const dy = y + sy - center;
          const dist = Math.hypot(dx, dy);
          if (dist < inner || dist > outer) {
            continue;
          }
          const turn = (Math.atan2(dy, dx) / (2 * Math.PI) + 1) % 1;
          if ((turn * RING_DASHES) % 1 < RING_DASH_ON) {
            covered += 1;
          }
        }
      }
      const i = (y * size + x) * 4;
      data[i] = r;
      data[i + 1] = g;
      data[i + 2] = b;
      data[i + 3] = Math.round((covered / RING_SUPERSAMPLE ** 2) * 255);
    }
  }
  return { width: size, height: size, data };
}

/** Scales the ring with the station dot: radius + 5 at zoom 10 (dot 4.5) and 14 (dot 9). */
export function ringSizeExpression(): ExpressionSpecification {
  return [
    "interpolate",
    ["linear"],
    ["zoom"],
    10,
    (4.5 + 5) / RING_INNER,
    14,
    1,
  ] as unknown as ExpressionSpecification;
}
