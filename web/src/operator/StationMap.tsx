// MapLibre map of every station, one circle layer colored by state.
//
// The map is created once per mount; each state change only calls
// `setData` on the one GeoJSON source. If the basemap style fails to load,
// it falls back to a blank style with a solid background so dots still
// render.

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
import {
  buildFeatures,
  circleColorExpression,
  circleRadiusExpression,
  fallbackStyle,
  readStateColors,
  readToken,
  type StationFeatureCollection,
} from "./mapData";

const STYLE_URL: string =
  (import.meta.env.VITE_MAP_STYLE_URL as string | undefined) ??
  "https://tiles.openfreemap.org/styles/positron";
const CENTER: [number, number] = [-73.97, 40.73];
const ZOOM = 11.5;
const SOURCE = "stations";
const LAYER = "stations";

interface Props {
  stations: Station[];
  selectedStationId: string | null;
  onSelect: (stationId: string) => void;
}

export default function StationMap({ stations, selectedStationId, onSelect }: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<MapLibreMap | null>(null);
  const data = useMemo(
    () => buildFeatures(stations, selectedStationId),
    [stations, selectedStationId],
  );
  // Latest values for handlers registered once at map creation.
  const dataRef = useRef<StationFeatureCollection>(data);
  dataRef.current = data;
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;

  useEffect(() => {
    if (containerRef.current === null) {
      return;
    }
    const map = new MapLibreMap({
      container: containerRef.current,
      style: STYLE_URL,
      center: CENTER,
      zoom: ZOOM,
    });
    mapRef.current = map;
    map.addControl(new NavigationControl({ showCompass: false }), "top-right");

    let styleLoaded = false;
    let fellBack = false;

    const addStationLayer = () => {
      styleLoaded = true;
      if (map.getSource(SOURCE) === undefined) {
        map.addSource(SOURCE, { type: "geojson", data: dataRef.current });
      }
      if (map.getLayer(LAYER) === undefined) {
        map.addLayer({
          id: LAYER,
          type: "circle",
          source: SOURCE,
          paint: {
            "circle-color": circleColorExpression(readStateColors()),
            "circle-radius": circleRadiusExpression(),
            "circle-stroke-color": readToken("--color-dot-outline"),
            "circle-stroke-width": ["case", ["get", "selected"], 3, 1],
          },
        });
      }
    };

    // `style.load` fires for the initial style and again after setStyle.
    map.on("style.load", addStationLayer);
    map.on("error", () => {
      // Only a failure before the style ever loaded means the basemap is
      // unusable; later errors (a missing tile) leave the map working.
      if (styleLoaded || fellBack) {
        return;
      }
      fellBack = true;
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

    // Re-read the tokens when the OS theme flips.
    const media = typeof window.matchMedia === "function"
      ? window.matchMedia("(prefers-color-scheme: dark)")
      : null;
    const onTheme = () => {
      if (map.getLayer(LAYER) === undefined) return;
      map.setPaintProperty(LAYER, "circle-color", circleColorExpression(readStateColors()));
      map.setPaintProperty(LAYER, "circle-stroke-color", readToken("--color-dot-outline"));
    };
    media?.addEventListener("change", onTheme);

    return () => {
      media?.removeEventListener("change", onTheme);
      map.remove();
      mapRef.current = null;
    };
  }, []);

  useEffect(() => {
    const source = mapRef.current?.getSource(SOURCE) as GeoJSONSource | undefined;
    void source?.setData(data);
  }, [data]);

  return <div ref={containerRef} className="station-map" role="region" aria-label="Station map" />;
}
