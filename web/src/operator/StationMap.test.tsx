import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Map as FakeMap } from "../test/maplibre-mock";
import StationMap from "./StationMap";
import { makeStation } from "../test/fixtures";
import { circleRadiusExpression } from "./mapData";
import { currentTheme, toggleTheme } from "../theme";

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  FakeMap.instances = [];
  localStorage.clear();
});

const stations = [makeStation({ station_id: "A1", state: "empty" })];

function lastMap(): FakeMap {
  return FakeMap.instances[FakeMap.instances.length - 1];
}

test("creates one map centered on NYC and adds the station layer on style load", () => {
  render(<StationMap stations={stations} selectedStationId={null} onSelect={() => {}} />);
  const map = lastMap();
  expect(FakeMap.instances).toHaveLength(1);
  expect(map.options.style).toBe("https://tiles.openfreemap.org/styles/positron");
  expect(map.options.center).toEqual([-73.97, 40.73]);
  expect(map.options.zoom).toBe(11.5);

  map.emit("style.load");
  expect(map.getLayer("stations")).toBeDefined();
  const layer = map.getLayer("stations") as unknown as { paint: Record<string, unknown> };
  expect(layer.paint["circle-radius"]).toEqual(circleRadiusExpression());
  expect(layer.paint["circle-stroke-color"]).toBeDefined();
  const data = map.getSource("stations")!.data as { features: unknown[] };
  expect(data.features).toHaveLength(1);
});

test("updates the one source with setData on new stations instead of recreating the map", () => {
  const { rerender } = render(
    <StationMap stations={stations} selectedStationId={null} onSelect={() => {}} />,
  );
  const map = lastMap();
  map.emit("style.load");
  rerender(
    <StationMap
      stations={[...stations, makeStation({ station_id: "B2" })]}
      selectedStationId={null}
      onSelect={() => {}}
    />,
  );
  expect(FakeMap.instances).toHaveLength(1);
  const data = map.getSource("stations")!.data as { features: unknown[] };
  expect(data.features).toHaveLength(2);
});

test("falls back to a blank background style when the style fails to load, then re-adds dots", () => {
  render(<StationMap stations={stations} selectedStationId={null} onSelect={() => {}} />);
  const map = lastMap();
  map.emit("error", { error: new Error("style fetch failed") });
  const style = map.style as { version: number; layers: { id: string; type: string }[] };
  expect(style.version).toBe(8);
  expect(style.layers[0]).toMatchObject({ id: "bg", type: "background" });
  map.emit("style.load");
  expect(map.getLayer("stations")).toBeDefined();
  // a later tile error does not swap styles again
  map.emit("error", { error: new Error("tile 404") });
  expect(map.style).toBe(style);
});

test("clicking a dot selects that station; unmount removes the map", () => {
  const onSelect = vi.fn();
  const { unmount } = render(
    <StationMap stations={stations} selectedStationId={null} onSelect={onSelect} />,
  );
  const map = lastMap();
  map.emit("style.load");
  map.emit("click", { features: [{ properties: { station_id: "A1" } }] }, "stations");
  expect(onSelect).toHaveBeenCalledWith("A1");
  unmount();
  expect(map.removed).toBe(true);
});

test("points MapLibre at its bundled worker file before any map is created", async () => {
  // Vite moves maplibre-gl into its dep cache (dev) or the app chunk (build),
  // so MapLibre's default "worker next to me" URL 404s and the map stays blank.
  const { workerUrlCalls } = await import("../test/maplibre-mock");
  expect(workerUrlCalls.length).toBeGreaterThan(0);
  expect(workerUrlCalls[0]).toMatch(/maplibre-gl-worker(-[\w-]+)?\.mjs/);
});

test("selecting a station flies the map to it", () => {
  const two = [
    makeStation({ station_id: "A1", lon: -73.97, lat: 40.73 }),
    makeStation({ station_id: "B2", lon: -73.99, lat: 40.75 }),
  ];
  const { rerender } = render(
    <StationMap stations={two} selectedStationId={null} onSelect={() => {}} />,
  );
  const map = lastMap();
  map.emit("style.load");
  expect(map.flyToCalls).toHaveLength(0);

  rerender(<StationMap stations={two} selectedStationId="B2" onSelect={() => {}} />);
  expect(map.flyToCalls).toEqual([
    expect.objectContaining({
      center: [-73.99, 40.75],
      zoom: 14,
      padding: { top: 40, bottom: 40, left: 360, right: 420 },
      duration: 900,
    }),
  ]);

  // Already zoomed in past 14: keep the closer zoom.
  map.zoom = 16;
  rerender(<StationMap stations={two} selectedStationId="A1" onSelect={() => {}} />);
  expect(map.flyToCalls[1]).toMatchObject({ center: [-73.97, 40.73], zoom: 16 });

  // A live update for the same selection doesn't move the camera again.
  rerender(<StationMap stations={[...two]} selectedStationId="A1" onSelect={() => {}} />);
  // An unknown station or clearing the selection doesn't move it either.
  rerender(<StationMap stations={two} selectedStationId="Z9" onSelect={() => {}} />);
  rerender(<StationMap stations={two} selectedStationId={null} onSelect={() => {}} />);
  expect(map.flyToCalls).toHaveLength(2);
});

test("theme change swaps the basemap without recreating the map", () => {
  render(<StationMap stations={stations} selectedStationId={null} onSelect={() => {}} />);
  const map = lastMap();
  map.emit("style.load");
  expect(map.styleCalls).toHaveLength(0);
  expect(currentTheme()).toBe("light");

  act(() => toggleTheme());
  expect(FakeMap.instances).toHaveLength(1);
  expect(map.styleCalls).toEqual([
    { style: "https://tiles.openfreemap.org/styles/dark", options: { diff: false } },
  ]);
  // The new style drops the station layer; style.load puts it back.
  expect(map.getLayer("stations")).toBeUndefined();
  map.emit("style.load");
  expect(map.getLayer("stations")).toBeDefined();

  act(() => toggleTheme());
  expect(map.styleCalls[1]).toEqual({
    style: "https://tiles.openfreemap.org/styles/positron",
    options: { diff: false },
  });
});

test("a basemap failure after a theme toggle falls back to the blank style, then re-adds dots", () => {
  render(<StationMap stations={stations} selectedStationId={null} onSelect={() => {}} />);
  const map = lastMap();
  map.emit("style.load");
  expect(map.getLayer("stations")).toBeDefined();

  act(() => toggleTheme());
  expect(map.styleCalls).toHaveLength(1);

  // The new (dark) style fails before it ever loads -- the dots are gone
  // until the fallback kicks in.
  map.emit("error", { error: new Error("dark style fetch failed") });
  expect(map.styleCalls).toHaveLength(2);
  const style = map.style as { version: number; layers: { id: string; type: string }[] };
  expect(style.version).toBe(8);
  expect(style.layers[0]).toMatchObject({ id: "bg", type: "background" });

  map.emit("style.load");
  expect(map.getLayer("stations")).toBeDefined();
});

test("starts on the dark basemap when the theme is dark", () => {
  localStorage.setItem("ops-theme", "dark");
  render(<StationMap stations={stations} selectedStationId={null} onSelect={() => {}} />);
  expect(lastMap().options.style).toBe("https://tiles.openfreemap.org/styles/dark");
  expect(lastMap().styleCalls).toHaveLength(0);
});

test("after falling back to the blank style, a theme change keeps the blank style", async () => {
  render(<StationMap stations={stations} selectedStationId={null} onSelect={() => {}} />);
  const map = lastMap();
  map.emit("error", { error: new Error("style fetch failed") });
  map.emit("style.load");

  expect(map.styleCalls).toHaveLength(1);

  // The basemap URL already failed; re-apply the blank style (in the new
  // theme's background) rather than trying a URL.
  await act(async () => toggleTheme());
  expect(map.styleCalls).toHaveLength(2);
  expect(map.styleCalls[1].style).toMatchObject({ version: 8 });
  map.emit("style.load");
  expect(map.getLayer("stations")).toBeDefined();
});

test("flyPadding overrides the default camera padding for a different panel layout", () => {
  const two = [
    makeStation({ station_id: "A1", lon: -73.97, lat: 40.73 }),
    makeStation({ station_id: "B2", lon: -73.99, lat: 40.75 }),
  ];
  const padding = { top: 40, bottom: 40, left: 420, right: 40 };
  const { rerender } = render(
    <StationMap stations={two} selectedStationId={null} onSelect={() => {}} flyPadding={padding} />,
  );
  rerender(
    <StationMap stations={two} selectedStationId="B2" onSelect={() => {}} flyPadding={padding} />,
  );
  expect(lastMap().flyToCalls[0]).toMatchObject({ padding });
});

test("below 900 px the camera uses even padding whatever flyPadding says", () => {
  const original = window.matchMedia;
  window.matchMedia = ((query: string) => ({ matches: query === "(max-width: 899px)" })) as never;
  try {
    const { rerender } = render(
      <StationMap
        stations={stations}
        selectedStationId={null}
        onSelect={() => {}}
        flyPadding={{ top: 40, bottom: 40, left: 420, right: 40 }}
      />,
    );
    rerender(
      <StationMap
        stations={stations}
        selectedStationId="A1"
        onSelect={() => {}}
        flyPadding={{ top: 40, bottom: 40, left: 420, right: 40 }}
      />,
    );
    expect(lastMap().flyToCalls[0]).toMatchObject({
      padding: { top: 40, bottom: 40, left: 40, right: 40 },
    });
  } finally {
    window.matchMedia = original;
  }
});

test("rings prop adds the forecast layer; no rings prop adds nothing", () => {
  const two = [
    makeStation({ station_id: "A1", lon: -73.97, lat: 40.73 }),
    makeStation({ station_id: "B2", lon: -73.99, lat: 40.75 }),
  ];
  const { unmount } = render(
    <StationMap stations={two} selectedStationId={null} onSelect={() => {}} />,
  );
  const plain = lastMap();
  plain.emit("style.load");
  expect(plain.layers.map((l) => l.id)).toEqual(["stations"]);
  expect(plain.getSource("forecast-rings")).toBeUndefined();
  expect(plain.images.size).toBe(0);
  unmount();

  const rings = [
    { stationId: "B2", kind: "docks" as const },
    { stationId: "Z9", kind: "bikes" as const }, // not in stations: skipped
  ];
  render(<StationMap stations={two} selectedStationId={null} onSelect={() => {}} rings={rings} />);
  const map = lastMap();
  map.emit("style.load");
  // Drawn above the station dots, from its own source.
  expect(map.layers.map((l) => l.id)).toEqual(["stations", "forecast-rings"]);
  const data = map.getSource("forecast-rings")!.data as {
    features: { geometry: { coordinates: number[] }; properties: unknown }[];
  };
  expect(data.features).toEqual([
    expect.objectContaining({
      geometry: { type: "Point", coordinates: [-73.99, 40.75] },
      properties: { station_id: "B2", kind: "docks" },
    }),
  ]);
  // A dashed ring image per kind, picked by the feature's kind.
  expect([...map.images.keys()].sort()).toEqual([
    "forecast-ring-bikes",
    "forecast-ring-docks",
  ]);
  const layer = map.getLayer("forecast-rings") as unknown as {
    type: string;
    layout: Record<string, unknown>;
  };
  expect(layer.type).toBe("symbol");
  expect(layer.layout["icon-image"]).toEqual(["concat", "forecast-ring-", ["get", "kind"]]);
  expect(layer.layout["icon-allow-overlap"]).toBe(true);
});

test("ring updates use setData, and a theme change redraws the ring images", () => {
  const { rerender } = render(
    <StationMap
      stations={stations}
      selectedStationId={null}
      onSelect={() => {}}
      rings={[{ stationId: "A1", kind: "bikes" }]}
    />,
  );
  const map = lastMap();
  map.emit("style.load");
  rerender(<StationMap stations={stations} selectedStationId={null} onSelect={() => {}} rings={[]} />);
  expect((map.getSource("forecast-rings")!.data as { features: unknown[] }).features).toHaveLength(0);

  act(() => toggleTheme());
  expect(map.images.size).toBe(0);
  map.emit("style.load");
  expect(map.getLayer("forecast-rings")).toBeDefined();
  expect(map.images.size).toBe(2);
});

