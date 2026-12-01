import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import PlannerView from "./PlannerView";
import { Map as FakeMap } from "../test/maplibre-mock";
import { makeStation } from "../test/fixtures";
import type { LiveState } from "../live";
import * as api from "../api";
import type { ForecastResponse, TrackRecord } from "../api";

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
vi.mock("../api", () => ({
  getForecast: vi.fn(),
  getTrackRecord: vi.fn(),
}));

const getForecast = vi.mocked(api.getForecast);
const getTrackRecord = vi.mocked(api.getTrackRecord);

const stations = [
  makeStation({ station_id: "A1", name: "W 52 St & 6 Ave", lat: 40.76, lon: -73.98 }),
  makeStation({ station_id: "B2", name: "E 47 St & Park Ave", lat: 40.75, lon: -73.97 }),
  makeStation({ station_id: "C3", name: "Quiet Pl" }),
];

// 6:57 in the test machine's own time zone, whatever that is.
const MADE_AT = new Date(2026, 10, 28, 6, 57).toISOString();

const FORECAST: ForecastResponse = {
  status: "ok",
  made_at: MADE_AT,
  threshold: 0.6,
  items: [
    {
      station_id: "A1",
      name: "W 52 St & 6 Ave",
      lat: 40.76,
      lon: -73.98,
      kind: "bikes",
      probability: 0.812,
      eta_minutes: 12,
      reason: "Usually loses ~6 bikes between 5:30 and 6 pm on weekdays.",
      bikes: 3,
      docks: 16,
    },
    {
      station_id: "B2",
      name: "E 47 St & Park Ave",
      lat: 40.75,
      lon: -73.97,
      kind: "docks",
      probability: 0.66,
      eta_minutes: 30,
      reason: "Usually fills ~4 docks around now.",
      bikes: 18,
      docks: 2,
    },
  ],
};

const RECORD: TrackRecord = {
  source: "backtest",
  label: "Tested on past data (Jun–Sep 2026)",
  hit_rate: 0.81,
  miss_rate: 0.09,
  checked: 1204,
  unscored: 37,
  events_unscored: 5,
  daily: [],
  threshold: 0.6,
};

function setLive(polledAt: string | null, loaded = true) {
  live.state = {
    polledAt,
    feedLastUpdated: polledAt,
    stations: loaded ? stations : [],
    alerts: [],
    loaded,
    staleAfterMinutes: 15,
  };
}

beforeEach(() => {
  setLive("2026-11-28T11:57:00.000Z");
  getForecast.mockResolvedValue(FORECAST);
  getTrackRecord.mockResolvedValue(RECORD);
});

afterEach(() => {
  FakeMap.instances = [];
  vi.clearAllMocks();
});

test("shows no-profile message", async () => {
  getForecast.mockResolvedValue({ status: "no_profile", made_at: null, threshold: null, items: [] });
  render(<PlannerView />);
  expect(await screen.findByText("Forecast data hasn't been loaded yet.")).toBeInTheDocument();
});

test("rows lead with the chance; a rough time only when it's under 30 min", async () => {
  render(<PlannerView />);
  const panel = screen.getByRole("complementary", { name: /likely to run out/i });
  expect(within(panel).getByRole("heading", { name: "Likely to run out" })).toBeInTheDocument();
  expect(within(panel).getByText("next 30 min")).toBeInTheDocument();
  expect(await within(panel).findByText("Out of bikes")).toBeInTheDocument();
  expect(within(panel).getByText("Out of docks")).toBeInTheDocument();
  const row = within(panel).getByRole("button", { name: /W 52 St & 6 Ave/ });
  expect(within(row).getByText("81% chance")).toBeInTheDocument();
  expect(within(row).getByText("~12 min")).toBeInTheDocument();
  // eta_minutes 30 means "no sooner than the horizon": no time is shown.
  const docksRow = within(panel).getByRole("button", { name: /E 47 St & Park Ave/ });
  expect(within(docksRow).getByText("66% chance")).toBeInTheDocument();
  expect(docksRow).not.toHaveTextContent("min");
  expect(
    within(panel).getByText(/Stations that are already empty or full are on the/),
  ).toHaveTextContent("Stations that are already empty or full are on the Operator tab.");
});

test("says when the list was updated, and when a refresh failed", async () => {
  const { rerender } = render(<PlannerView />);
  const panel = screen.getByRole("complementary", { name: /likely to run out/i });
  expect(await within(panel).findByText("Updated 6:57")).toBeInTheDocument();

  // The next poll's refresh fails: the old list stays, and says so.
  getForecast.mockRejectedValueOnce(new Error("network"));
  setLive("2026-11-28T12:02:00.000Z");
  rerender(<PlannerView />);
  expect(await within(panel).findByText("Updated 6:57 · couldn't refresh")).toBeInTheDocument();
  expect(within(panel).getByText("Out of bikes")).toBeInTheDocument();
});

test("a failed prediction says the forecast is unavailable", async () => {
  getForecast.mockResolvedValue({ ...FORECAST, status: "unavailable", items: [] });
  render(<PlannerView />);
  expect(await screen.findByText("Forecast is temporarily unavailable.")).toBeInTheDocument();
  expect(screen.queryByText(/No stations look likely/)).toBeNull();
});

test("an empty forecast says nothing is likely to run out", async () => {
  getForecast.mockResolvedValue({ ...FORECAST, items: [] });
  render(<PlannerView />);
  expect(
    await screen.findByText("No stations look likely to run out in the next 30 min."),
  ).toBeInTheDocument();
});

test("selecting a row flies the map and shows the reason", async () => {
  render(<PlannerView />);
  const map = FakeMap.instances[0];
  act(() => map.emit("style.load"));
  const row = await screen.findByRole("button", { name: /W 52 St & 6 Ave/ });
  expect(screen.queryByText(FORECAST.items[0].reason)).toBeNull();

  fireEvent.click(row);
  expect(row).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByText(FORECAST.items[0].reason)).toBeInTheDocument();
  expect(screen.getByText("3 bikes now")).toBeInTheDocument();
  expect(screen.getByText("81% chance")).toBeInTheDocument();
  expect(map.flyToCalls).toHaveLength(1);
  expect(map.flyToCalls[0]).toMatchObject({
    center: [-73.98, 40.76],
    padding: { top: 40, bottom: 40, left: 360, right: 420 },
  });

  // Clicking again collapses it.
  fireEvent.click(row);
  expect(row).toHaveAttribute("aria-expanded", "false");
});

test("clicking a ringed station on the map expands its row", async () => {
  render(<PlannerView />);
  const map = FakeMap.instances[0];
  act(() => map.emit("style.load"));
  await screen.findByRole("button", { name: /E 47 St & Park Ave/ });
  act(() => {
    map.emit("click", { features: [{ properties: { station_id: "B2" } }] }, "stations");
  });
  expect(screen.getByRole("button", { name: /E 47 St & Park Ave/ })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(screen.getByText("2 docks now")).toBeInTheDocument();
});

test("forecast stations get rings on the map", async () => {
  render(<PlannerView />);
  const map = FakeMap.instances[0];
  act(() => map.emit("style.load"));
  await screen.findByText("Out of bikes");
  const rings = map.getSource("forecast-rings")!.data as {
    features: { properties: { station_id: string; kind: string } }[];
  };
  expect(rings.features.map((f) => f.properties)).toEqual([
    { station_id: "A1", kind: "bikes" },
    { station_id: "B2", kind: "docks" },
  ]);
});

test("refetches on poll tick", async () => {
  const { rerender } = render(<PlannerView />);
  await screen.findByText("Out of bikes");
  expect(getForecast).toHaveBeenCalledTimes(1);
  expect(getTrackRecord).toHaveBeenCalledTimes(1);

  // A re-render without a new poll doesn't refetch.
  rerender(<PlannerView />);
  expect(getForecast).toHaveBeenCalledTimes(1);

  setLive("2026-11-28T12:02:00.000Z");
  getForecast.mockResolvedValue({ ...FORECAST, items: [FORECAST.items[1]] });
  rerender(<PlannerView />);
  expect(getForecast).toHaveBeenCalledTimes(2);
  expect(getTrackRecord).toHaveBeenCalledTimes(2);
  await screen.findByText("Out of docks");
  expect(screen.queryByText("Out of bikes")).toBeNull();
});

test("a failed fetch shows a retry message, and retrying recovers", async () => {
  getForecast.mockRejectedValueOnce(new Error("network"));
  render(<PlannerView />);
  expect(await screen.findByText("Couldn't load the forecast.")).toBeInTheDocument();
  fireEvent.click(screen.getAllByRole("button", { name: "Try again" })[0]);
  expect(await screen.findByText("Out of bikes")).toBeInTheDocument();
  expect(screen.queryByText("Couldn't load the forecast.")).toBeNull();
});

test("shows the track record card on the left", async () => {
  render(<PlannerView />);
  const card = screen.getByRole("region", { name: "Track record" });
  expect(await within(card).findByText("81%")).toBeInTheDocument();
});
