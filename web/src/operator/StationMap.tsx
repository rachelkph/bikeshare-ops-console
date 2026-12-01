// MapLibre map of every station, one circle layer colored by state, plus
// (Planner only) a layer of dashed forecast rings drawn above the dots.
//
// The map is created once per mount; each state change only calls
// `setData` on the one GeoJSON source. The basemap follows the light/dark
// theme via setStyle, and selecting a station glides the camera to it. If
// the basemap style fails to load, it falls back to a blank style with a
// solid background so dots still render.

import { useEffect, useMemo, useRef } from "react";
import { Map as MapLibreMap, NavigationControl, setWorkerUrl, type GeoJSONSource } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
// MapLibre finds its web worker "next to" its own module file. Vite moves that
// module (into the dep cache in dev, into the app chunk in a build), so the
// default URL 404s and nothing renders. Point it at the real worker file;
// `?url` makes Vite serve it in dev and emit it as an asset in the build.
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";

setWorkerUrl(workerUrl);
import type { Station } from "../api";
import { useTheme, type Theme } from "../theme";
import {
  buildFeatures,
  buildRingFeatures,
  circleColorExpression,
  circleRadiusExpression,
  circleSortKeyExpression,
  fallbackStyle,
  readStateColors,
  readToken,
  RING_IMAGE_PREFIX,
  RING_PIXEL_RATIO,
  ringImage,
  ringSizeExpression,
  type Ring,
  type RingFeatureCollection,
  type RingKind,
  type StationFeatureCollection,
} from "./mapData";

const STYLE_URLS: Record<Theme, string> = {
  light:
    (import.meta.env.VITE_MAP_STYLE_URL as string | undefined) ??
    "https://tiles.openfreemap.org/styles/positron",
  dark:
    (import.meta.env.VITE_MAP_STYLE_URL_DARK as string | undefined) ??
    "https://tiles.openfreemap.org/styles/dark",
};
const CENTER: [number, number] = [-73.97, 40.73];
const ZOOM = 11.5;
const SOURCE = "stations";
const LAYER = "stations";
const RING_SOURCE = "forecast-rings";
const RING_LAYER = "forecast-rings";
const RING_COLOR_TOKENS: Record<RingKind, string> = {
  bikes: "--color-empty",
  docks: "--color-full",
};
const FLY_ZOOM = 14;
// Keeps the station clear of the Operator's floating panels (left column,
// right queue). Views with other layouts pass their own `flyPadding`.
const FLY_PADDING: FlyPadding = { top: 40, bottom: 40, left: 360, right: 420 };
// Below this width the panels stack under the map instead of covering it.
const NARROW_QUERY = "(max-width: 899px)";
const NARROW_PADDING: FlyPadding = { top: 40, bottom: 40, left: 40, right: 40 };

export interface FlyPadding {
  top: number;
  bottom: number;
  left: number;
  right: number;
}

function cameraPadding(wide: FlyPadding): FlyPadding {
  const narrow = typeof window.matchMedia === "function" && window.matchMedia(NARROW_QUERY).matches;
  return narrow ? NARROW_PADDING : wide;
}

interface Props {
  stations: Station[];
  selectedStationId: string | null;
  onSelect: (stationId: string) => void;
  /** Camera padding when flying to a selection on wide screens (below 900 px it's even). */
  flyPadding?: FlyPadding;
  /** Planner: a dashed ring around each station likely to run out (red bikes, amber docks). */
  rings?: Ring[];
}

export default function StationMap({
  stations,
  selectedStationId,
  onSelect,
  flyPadding = FLY_PADDING,
  rings,
}: Props) {
  const theme = useTheme();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<MapLibreMap | null>(null);
  const data = useMemo(
    () => buildFeatures(stations, selectedStationId),
    [stations, selectedStationId],
  );
  const ringData = useMemo(
    () => (rings === undefined ? null : buildRingFeatures(stations, rings)),
    [stations, rings],
  );
  // Latest values for handlers registered once at map creation.
  const dataRef = useRef<StationFeatureCollection>(data);
  dataRef.current = data;
  const ringDataRef = useRef<RingFeatureCollection | null>(ringData);
  ringDataRef.current = ringData;
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;
  const stationsRef = useRef(stations);
  stationsRef.current = stations;
  const themeRef = useRef(theme);
  themeRef.current = theme;
  const flyPaddingRef = useRef(flyPadding);
  flyPaddingRef.current = flyPadding;
  // Set once the basemap URL has failed and the blank style stands in.
  const fellBackRef = useRef(false);
  // Set once the current style finishes loading; reset right before a new
  // style is requested (theme change) so a failure in *that* style can
  // still trigger the blank-fallback path below, instead of being ignored
  // because an earlier style once loaded successfully.
  const styleLoadedRef = useRef(false);

  useEffect(() => {
    if (containerRef.current === null) {
      return;
    }
    const map = new MapLibreMap({
      container: containerRef.current,
      style: STYLE_URLS[themeRef.current],
      center: CENTER,
      zoom: ZOOM,
    });
    mapRef.current = map;
    map.addControl(new NavigationControl({ showCompass: false }), "top-right");

    const addStationLayer = () => {
      styleLoadedRef.current = true;
      if (map.getSource(SOURCE) === undefined) {
        map.addSource(SOURCE, { type: "geojson", data: dataRef.current });
      }
      if (map.getLayer(LAYER) === undefined) {
        map.addLayer({
          id: LAYER,
          type: "circle",
          source: SOURCE,
          layout: { "circle-sort-key": circleSortKeyExpression() },
          paint: {
            "circle-color": circleColorExpression(readStateColors()),
            "circle-radius": circleRadiusExpression(),
            "circle-stroke-color": readToken("--color-dot-outline"),
            "circle-stroke-width": ["case", ["get", "selected"], 3, 1],
          },
        });
      }
      addRingLayer();
    };

    // Rings draw from their own source above the dots. Without a `rings`
    // prop (Operator, Rider) nothing is added. The ring images are redrawn
    // on every style load so they pick up the current theme's colors.
    const addRingLayer = () => {
      const ringData = ringDataRef.current;
      if (ringData === null) {
        return;
      }
      for (const kind of Object.keys(RING_COLOR_TOKENS) as RingKind[]) {
        const id = `${RING_IMAGE_PREFIX}${kind}`;
        if (map.hasImage(id)) {
          map.removeImage(id);
        }
        map.addImage(id, ringImage(readToken(RING_COLOR_TOKENS[kind])), {
          pixelRatio: RING_PIXEL_RATIO,
        });
      }
      if (map.getSource(RING_SOURCE) === undefined) {
        map.addSource(RING_SOURCE, { type: "geojson", data: ringData });
      }
      if (map.getLayer(RING_LAYER) === undefined) {
        map.addLayer({
          id: RING_LAYER,
          type: "symbol",
          source: RING_SOURCE,
          layout: {
            "icon-image": ["concat", RING_IMAGE_PREFIX, ["get", "kind"]],
            "icon-size": ringSizeExpression(),
            "icon-allow-overlap": true,
            "icon-ignore-placement": true,
          },
        });
      }
    };

    // `style.load` fires for the initial style and again after setStyle.
    map.on("style.load", addStationLayer);
    map.on("error", () => {
      // Only a failure before the style ever loaded means the basemap is
      // unusable; later errors (a missing tile) leave the map working.
      if (styleLoadedRef.current || fellBackRef.current) {
        return;
      }
      fellBackRef.current = true;
      map.setStyle(fallbackStyle(readToken("--color-map-bg")));
    });
    map.on("click", LAYER, (e) => {
      const id = e.features?.[0]?.properties?.station_id;
      if (typeof id === "string") {
        onSelectRef.current(id);
      }
    });
    map.on("mouseenter", LAYER, () => {
      map.getCanvas().style.cursor = "pointer";
    });
    map.on("mouseleave", LAYER, () => {
      map.getCanvas().style.cursor = "";
    });

    return () => {
      map.remove();
      mapRef.current = null;
    };
  }, []);

  useEffect(() => {
    const source = mapRef.current?.getSource(SOURCE) as GeoJSONSource | undefined;
    void source?.setData(data);
  }, [data]);

  useEffect(() => {
    if (ringData === null) {
      return;
    }
    const source = mapRef.current?.getSource(RING_SOURCE) as GeoJSONSource | undefined;
    void source?.setData(ringData);
  }, [ringData]);

  // Swap the basemap when the theme changes (the mount effect already used
  // the current one). A full swap drops our layer; style.load re-adds it with
  // colors read from the new theme's tokens.
  const shownTheme = useRef(theme);
  useEffect(() => {
    const map = mapRef.current;
    if (map === null || shownTheme.current === theme) {
      return;
    }
    shownTheme.current = theme;
    if (!fellBackRef.current) {
      // Reset so a failure in this new style (rather than the one that just
      // loaded fine) re-triggers the blank-fallback path above.
      styleLoadedRef.current = false;
      map.setStyle(STYLE_URLS[theme], { diff: false });
      return;
    }
    // The basemap URL failed earlier: keep the blank style, recolored. App
    // sets <html data-theme> in its own effect, which runs after this one,
    // so read the background token once the effects have flushed.
    queueMicrotask(() => {
      if (mapRef.current === map) {
        map.setStyle(fallbackStyle(readToken("--color-map-bg")), { diff: false });
      }
    });
  }, [theme]);

  // Glide to a newly selected station. Only the selection triggers this, so
  // live updates for the same station leave the camera alone.
  useEffect(() => {
    const map = mapRef.current;
    if (map === null || selectedStationId === null) {
      return;
    }
    const station = stationsRef.current.find((s) => s.station_id === selectedStationId);
    if (station === undefined) {
      return;
    }
    map.flyTo({
      center: [station.lon, station.lat],
      zoom: Math.max(map.getZoom(), FLY_ZOOM),
      padding: cameraPadding(flyPaddingRef.current),
      duration: 900,
    });
  }, [selectedStationId]);

  return <div ref={containerRef} className="station-map" role="region" aria-label="Station map" />;
}
