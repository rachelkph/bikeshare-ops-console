import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import RiderView from "./RiderView";
import { Map as FakeMap } from "../test/maplibre-mock";
import { NOW, makeStation } from "../test/fixtures";
import type { LiveState } from "../live";

const live: { state: LiveState; connected: boolean } = {
  state: {
    polledAt: null,
    feedLastUpdated: null,
    stations: [],
    alerts: [],
    loaded: false,
    staleAfterMinutes: null,
  },
  connected: true,
};

vi.mock("../live", () => ({ useLive: () => live }));

// One station at each example landmark, plus a low one and its neighbors.
const stations = [
  makeStation({ station_id: "US", name: "E 17 St & Broadway", lat: 40.7359, lon: -73.9906 }),
  makeStation({ station_id: "GC", name: "Pershing Square N", lat: 40.7527, lon: -73.9772 }),
  makeStation({ station_id: "BBP", name: "Old Fulton St", lat: 40.7003, lon: -73.9961 }),
  makeStation({
    station_id: "LOW",
    name: "W 4 St & 7 Ave",
    lat: 40.7339,
    lon: -74.0027,
    bikes: 1,
    ebikes: 0,
    docks: 18,
  }),
  makeStation({ station_id: "NEXT", name: "Christopher St", lat: 40.7334, lon: -74.0048, bikes: 7 }),
  makeStation({ station_id: "EMPTYISH", name: "Grove St", lat: 40.734, lon: -74.003, bikes: 2 }),
];

function setLive(state: Partial<LiveState> = {}, connected = true) {
  live.state = {
    polledAt: "2026-11-28T11:57:00.000Z",
    feedLastUpdated: "2026-11-28T11:56:00.000Z",
    stations,
    alerts: [],
    loaded: true,
    staleAfterMinutes: 15,
    ...state,
  };
  live.connected = connected;
}

function cards() {
  return screen.queryAllByRole("article");
}

function lastMap(): FakeMap {
  return FakeMap.instances[FakeMap.instances.length - 1];
}

/** Taps a station dot on the (fake) map. */
function tapStation(id: string) {
  act(() => lastMap().emit("click", { features: [{ properties: { station_id: id } }] }, "stations"));
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(NOW));
  localStorage.clear();
  setLive();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  FakeMap.instances = [];
  localStorage.clear();
});

test("while loading, says so and shows no cards", () => {
  setLive({ loaded: false, polledAt: null, stations: [] });
  render(<RiderView />);
  expect(screen.getByRole("heading", { name: "My stations" })).toBeInTheDocument();
  expect(screen.getByText("Loading live data…")).toBeInTheDocument();
  expect(cards()).toHaveLength(0);
});

test("first visit shows three labeled examples, live, with no Remove and nothing stored", () => {
  render(<RiderView />);
  expect(
    screen.getByText("These are examples. Tap any station on the map to save your own."),
  ).toBeInTheDocument();
  expect(screen.getByText("Live · updated 3 min ago")).toBeInTheDocument();
  const shown = cards();
  expect(shown).toHaveLength(3);
  expect(within(shown[0]).getByText("Example · Union Square")).toBeInTheDocument();
  expect(within(shown[0]).getByText("E 17 St & Broadway")).toBeInTheDocument();
  expect(within(shown[1]).getByText("Example · Grand Central")).toBeInTheDocument();
  expect(within(shown[2]).getByText("Example · Brooklyn Bridge Park")).toBeInTheDocument();
  expect(within(shown[0]).getByText("Looks good")).toBeInTheDocument();
  expect(within(shown[0]).getByText("Reported 2 min ago")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Remove/ })).toBeNull();
  expect(localStorage.getItem("rider-saved")).toBeNull();
});

test("is read-only: no alert queue and nothing to acknowledge", () => {
  render(<RiderView />);
  expect(screen.queryByText("Needs attention")).toBeNull();
  expect(screen.queryByRole("button", { name: /Acknowledge/ })).toBeNull();
});

test("saving a station replaces the examples and persists it", () => {
  render(<RiderView />);
  tapStation("LOW");

  const save = screen.getByRole("form", { name: "Save W 4 St & 7 Ave" });
  fireEvent.change(within(save).getByLabelText("Label"), { target: { value: "  Home  " } });
  fireEvent.click(within(save).getByRole("button", { name: "Save" }));

  expect(screen.queryByRole("form")).toBeNull();
  expect(
    screen.queryByText("These are examples. Tap any station on the map to save your own."),
  ).toBeNull();
  const shown = cards();
  expect(shown).toHaveLength(1);
  expect(within(shown[0]).getByText("Home")).toBeInTheDocument();
  expect(within(shown[0]).getByText("W 4 St & 7 Ave")).toBeInTheDocument();
  expect(JSON.parse(localStorage.getItem("rider-saved")!)).toEqual([{ id: "LOW", label: "Home" }]);
});

test("a blank label saves as Saved, and labels stop at 24 characters", () => {
  render(<RiderView />);
  tapStation("NEXT");
  const input = screen.getByLabelText("Label");
  expect(input).toHaveAttribute("maxLength", "24");
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(JSON.parse(localStorage.getItem("rider-saved")!)).toEqual([{ id: "NEXT", label: "Saved" }]);
});

test("saved stations come back on the next visit", () => {
  localStorage.setItem("rider-saved", JSON.stringify([{ id: "GC", label: "Work" }]));
  render(<RiderView />);
  const shown = cards();
  expect(shown).toHaveLength(1);
  expect(within(shown[0]).getByText("Work")).toBeInTheDocument();
});

test("remove takes a station off the list and out of storage, leaving an empty list", () => {
  localStorage.setItem(
    "rider-saved",
    JSON.stringify([
      { id: "GC", label: "Work" },
      { id: "US", label: "Gym" },
    ]),
  );
  render(<RiderView />);
  fireEvent.click(screen.getByRole("button", { name: "Remove Work" }));
  expect(cards()).toHaveLength(1);
  expect(JSON.parse(localStorage.getItem("rider-saved")!)).toEqual([{ id: "US", label: "Gym" }]);

  fireEvent.click(screen.getByRole("button", { name: "Remove Gym" }));
  expect(cards()).toHaveLength(0);
  expect(localStorage.getItem("rider-saved")).toBe("[]");
  // An emptied list stays empty; the examples don't come back.
  expect(screen.getByText("Tap any station on the map to save it here.")).toBeInTheDocument();
});

test("a low station lists nearby stations that have bikes, and tapping one flies there", () => {
  localStorage.setItem("rider-saved", JSON.stringify([{ id: "LOW", label: "Home" }]));
  render(<RiderView />);
  const card = cards()[0];
  expect(within(card).getByText("Low on bikes")).toBeInTheDocument();
  const alts = within(card).getByRole("list", { name: "Nearby with bikes" });
  const items = within(alts).getAllByRole("button");
  // Grove St (2 bikes) is closer but low too, so it's left out.
  expect(items[0]).toHaveTextContent("Christopher St");
  expect(items[0]).toHaveTextContent("7 bikes");
  expect(within(alts).queryByText("Grove St")).toBeNull();

  lastMap().emit("style.load");
  fireEvent.click(items[0]);
  expect(lastMap().flyToCalls.at(-1)).toMatchObject({ center: [-74.0048, 40.7334] });
});

test("a healthy station shows no nearby list", () => {
  localStorage.setItem("rider-saved", JSON.stringify([{ id: "GC", label: "Work" }]));
  render(<RiderView />);
  expect(within(cards()[0]).queryByRole("list")).toBeNull();
});

test("tapping a card flies the map to it with room for the left panel", () => {
  localStorage.setItem("rider-saved", JSON.stringify([{ id: "GC", label: "Work" }]));
  render(<RiderView />);
  fireEvent.click(within(cards()[0]).getByRole("button", { name: /^Work/ }));
  expect(lastMap().flyToCalls.at(-1)).toMatchObject({
    center: [-73.9772, 40.7527],
    padding: { top: 40, bottom: 40, left: 420, right: 40 },
  });
});

test("tapping an already saved station on the map offers no save card", () => {
  localStorage.setItem("rider-saved", JSON.stringify([{ id: "GC", label: "Work" }]));
  render(<RiderView />);
  tapStation("GC");
  expect(screen.queryByRole("form")).toBeNull();
});

test("the save card can be dismissed", () => {
  render(<RiderView />);
  tapStation("NEXT");
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("form")).toBeNull();
});

test("saving works when storage throws", () => {
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("QuotaExceededError");
  });
  render(<RiderView />);
  tapStation("NEXT");
  fireEvent.change(screen.getByLabelText("Label"), { target: { value: "Home" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  const shown = cards();
  expect(shown).toHaveLength(1);
  expect(within(shown[0]).getByText("Home")).toBeInTheDocument();
});

test("a saved station missing from the feed can still be removed", () => {
  localStorage.setItem("rider-saved", JSON.stringify([{ id: "GONE", label: "Old spot" }]));
  render(<RiderView />);
  expect(screen.getByText("This station isn't in the live feed right now.")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Remove Old spot" }));
  expect(cards()).toHaveLength(0);
});
