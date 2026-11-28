import { render } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Map as FakeMap } from "../test/maplibre-mock";
import StationMap from "./StationMap";
import { makeStation } from "../test/fixtures";

afterEach(() => {
  FakeMap.instances = [];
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
  expect(layer.paint["circle-radius"]).toEqual(["match", ["get", "state"], ["ok", "inactive"], 4, 7]);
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
