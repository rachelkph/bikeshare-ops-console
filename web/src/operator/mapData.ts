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
