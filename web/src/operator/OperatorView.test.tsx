import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import OperatorView from "./OperatorView";
import { Map as FakeMap } from "../test/maplibre-mock";
import { NOW, makeAlert, makeStation } from "../test/fixtures";
import type { LiveState } from "../live";
import * as api from "../api";

// Mirrors OperatorView's own re-render tick (not exported).
const TICK_MS = 15_000;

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
  getHistory: vi.fn(() => new Promise(() => {})),
  postAck: vi.fn(),
}));

const postAck = vi.mocked(api.postAck);

function setLive(state: Partial<LiveState>, connected = true) {
  live.state = {
    polledAt: "2026-11-28T11:57:00.000Z",
    feedLastUpdated: "2026-11-28T11:56:00.000Z",
    stations: [],
    alerts: [],
    loaded: true,
    staleAfterMinutes: 15,
    ...state,
  };
  live.connected = connected;
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(NOW));
});

afterEach(() => {
  vi.useRealTimers();
  FakeMap.instances = [];
});

const stations = [
  makeStation({ station_id: "A1", name: "W 4 St", state: "empty" }),
  makeStation({ station_id: "B2", name: "Broadway", state: "full" }),
  makeStation({ station_id: "C3", name: "Quiet Pl", state: "ok" }),
];
const alerts = [
  makeAlert({ id: 1, station_id: "A1", name: "W 4 St", kind: "empty", reason: "empty reason" }),
  makeAlert({ id: 2, station_id: "B2", name: "Broadway", kind: "full", reason: "full reason" }),
];

test("Loading… before the first load", () => {
  live.state = {
    polledAt: null,
    feedLastUpdated: null,
    stations: [],
    alerts: [],
    loaded: false,
    staleAfterMinutes: null,
  };
  render(<OperatorView />);
  expect(screen.getByRole("heading", { name: "Fleet status" })).toBeInTheDocument();
  expect(screen.getByText("Loading…")).toBeInTheDocument();
  // The map is up from the start, so it doesn't pop in once data arrives.
  expect(screen.getByRole("region", { name: "Station map" })).toBeInTheDocument();
});

test("Waiting for first poll when polledAt is null", () => {
  setLive({ polledAt: null, feedLastUpdated: null });
  render(<OperatorView />);
  expect(screen.getByText(/waiting for first poll/i)).toBeInTheDocument();
});

test("status card shows live data age and the station total", () => {
  setLive({ stations, alerts });
  render(<OperatorView />);
  expect(screen.getByText("Live · updated 3 min ago")).toBeInTheDocument();
  expect(screen.queryByText("reconnecting…")).toBeNull();
  expect(screen.getByText("3")).toHaveClass("op-total-value");
  expect(screen.getByText("stations monitored")).toBeInTheDocument();
});

test("status card drops Live and shows reconnecting when disconnected", () => {
  setLive({ stations, alerts }, false);
  render(<OperatorView />);
  expect(screen.getByText("Updated 3 min ago")).toBeInTheDocument();
  expect(screen.queryByText(/live/i)).toBeNull();
  expect(screen.getByText("reconnecting…")).toBeInTheDocument();
});

test("Needs attention panel shows a count badge of the visible alerts", () => {
  setLive({ stations, alerts });
  render(<OperatorView />);
  const queue = screen.getByRole("complementary", { name: /needs attention/i });
  expect(within(queue).getByRole("heading", { name: "Needs attention 2" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /full\s*1/i }));
  expect(within(queue).getByRole("heading", { name: "Needs attention 1" })).toBeInTheDocument();
});

test("Feed not updating banner when a feed_stale alert is open", () => {
  setLive({ stations, alerts });
  const { unmount } = render(<OperatorView />);
  expect(screen.queryByText(/feed not updating/i)).toBeNull();
  unmount();

  setLive({
    stations,
    alerts: [
      ...alerts,
      makeAlert({ id: 3, kind: "feed_stale", station_id: null, name: null, severity: 4 }),
    ],
  });
  render(<OperatorView />);
  const alertNode = screen.getByRole("alert");
  expect(alertNode).toHaveTextContent(/feed not updating/i);
  // The changing age sits outside the live region, so it isn't re-announced.
  expect(alertNode).not.toHaveTextContent(/ago/);
  expect(screen.getByText(/last feed update 4 min ago/i)).toBeInTheDocument();
});

test("Data not updating banner once the last poll is older than the server threshold", () => {
  // NOW is 12:00; last poll at 11:40 (20 min) with a 15-minute threshold.
  setLive({ stations, alerts, polledAt: "2026-11-28T11:40:00.000Z", staleAfterMinutes: 15 });
  render(<OperatorView />);
  const alertNode = screen.getByRole("alert");
  expect(alertNode).toHaveTextContent(/^Data not updating/);
  expect(alertNode).not.toHaveTextContent(/ago/);
  expect(screen.getByText(/last poll 20 min ago/i)).toBeInTheDocument();
});

test("no Data not updating banner within the threshold", () => {
  setLive({ stations, alerts, polledAt: "2026-11-28T11:50:00.000Z", staleAfterMinutes: 15 });
  const { unmount } = render(<OperatorView />);
  expect(screen.queryByText(/data not updating/i)).toBeNull();
  unmount();

  // The threshold comes from the server: 5 minutes makes 10 min too old.
  setLive({ stations, alerts, polledAt: "2026-11-28T11:50:00.000Z", staleAfterMinutes: 5 });
  render(<OperatorView />);
  expect(screen.getByRole("alert")).toHaveTextContent(/data not updating/i);
});

test("a tile filters the list and the map; clicking again clears it", () => {
  setLive({ stations, alerts });
  render(<OperatorView />);
  const list = screen.getByRole("complementary", { name: /needs attention/i });
  expect(within(list).getAllByRole("button")).toHaveLength(2);

  act(() => {
    FakeMap.instances[0].emit("style.load");
  });
  const source = () =>
    FakeMap.instances[0].getSource("stations")!.data as { features: unknown[] };
  expect(source().features).toHaveLength(3);

  const fullTile = screen.getByRole("button", { name: /full\s*1/i });
  fireEvent.click(fullTile);
  expect(within(list).getAllByRole("button")).toHaveLength(1);
  expect(within(list).getByRole("button", { name: /broadway/i })).toBeInTheDocument();
  expect(source().features).toHaveLength(1);
  expect(FakeMap.instances).toHaveLength(1);

  fireEvent.click(fullTile);
  expect(within(list).getAllByRole("button")).toHaveLength(2);
  expect(source().features).toHaveLength(3);
});

test("clicking a map dot expands that station's alert; a quiet station shows its detail", () => {
  setLive({ stations, alerts });
  render(<OperatorView />);
  const map = FakeMap.instances[0];
  act(() => {
    map.emit("style.load");
    map.emit("click", { features: [{ properties: { station_id: "B2" } }] }, "stations");
  });
  expect(screen.getByRole("button", { name: /broadway/i })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(screen.getByText("full reason")).toBeInTheDocument();

  act(() => {
    map.emit("click", { features: [{ properties: { station_id: "C3" } }] }, "stations");
  });
  expect(screen.getByRole("region", { name: "Quiet Pl" })).toBeInTheDocument();
  expect(screen.queryByText("full reason")).toBeNull();
});

test("clicking the selected row again collapses it", () => {
  setLive({ stations, alerts });
  render(<OperatorView />);
  const row = screen.getByRole("button", { name: /w 4 st/i });
  fireEvent.click(row);
  expect(row).toHaveAttribute("aria-expanded", "true");
  fireEvent.click(row);
  expect(row).toHaveAttribute("aria-expanded", "false");
});

test("a demo ack sticks even once a later poll re-delivers the same unacknowledged alert", () => {
  setLive({ stations, alerts });
  render(<OperatorView />);

  fireEvent.click(screen.getByRole("button", { name: /w 4 st/i }));
  fireEvent.change(screen.getByLabelText("Note"), { target: { value: "truck en route" } });
  fireEvent.click(screen.getByRole("button", { name: "Acknowledge" }));

  expect(screen.getByText("Acknowledged just now")).toBeInTheDocument();
  expect(screen.getByText("Demo: your acknowledgments aren't saved")).toBeInTheDocument();
  expect(postAck).not.toHaveBeenCalled();

  // A later poll re-delivers the same alert, still open server-side (a
  // fresh object, acknowledged_at still null) — the demo ack must stick.
  setLive({ stations, alerts: alerts.map((a) => ({ ...a })) });
  act(() => {
    vi.advanceTimersByTime(TICK_MS);
  });

  expect(screen.getByText("Acknowledged just now")).toBeInTheDocument();
  expect(screen.getByText("Demo: your acknowledgments aren't saved")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Acknowledge" })).toBeNull();
});

test("clicking an alert row flies the map to its station", () => {
  setLive({ stations, alerts });
  render(<OperatorView />);
  const map = FakeMap.instances[0];
  act(() => map.emit("style.load"));
  fireEvent.click(screen.getByRole("button", { name: /broadway/i }));
  expect(map.flyToCalls).toHaveLength(1);
  expect(map.flyToCalls[0]).toMatchObject({ center: [stations[1].lon, stations[1].lat] });
});
