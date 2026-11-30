import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import StationDetail from "./StationDetail";
import { NOW, makeAlert, makeStation } from "../test/fixtures";
import * as api from "../api";

vi.mock("../api", () => ({
  getHistory: vi.fn(),
  postAck: vi.fn(),
}));

const getHistory = vi.mocked(api.getHistory);
const postAck = vi.mocked(api.postAck);

beforeEach(() => {
  getHistory.mockResolvedValue({
    station_id: "A1",
    points: [
      { t: "2026-11-28T06:00:00.000Z", bikes: 8, docks: 12 },
      { t: "2026-11-28T12:00:00.000Z", bikes: 0, docks: 20 },
    ],
  });
});

afterEach(() => {
  vi.clearAllMocks();
});

const station = makeStation({ bikes: 0, ebikes: 0, docks: 20, capacity: 20, state: "empty" });

test("shows the server's reason as-is, data age and the 6 h chart", async () => {
  render(
    <StationDetail
      station={station}
      alert={makeAlert({ reason: "0 bikes for 14 h 36 min while renting" })}
      now={NOW}
    />,
  );
  expect(screen.getByText("0 bikes for 14 h 36 min while renting")).toBeInTheDocument();
  expect(screen.getByText("Reported 2 min ago · last 6 h")).toBeInTheDocument();
  expect(screen.getByText("loading…")).toBeInTheDocument();
  expect(
    await screen.findByRole("img", { name: "Bikes over the last 6 hours: 8 → 0" }),
  ).toBeInTheDocument();
  expect(getHistory).toHaveBeenCalledWith("A1", 6);
});

test("detail shows three stat boxes", async () => {
  render(
    <StationDetail
      station={makeStation({ bikes: 3, ebikes: 1, docks: 16, capacity: 19 })}
      alert={makeAlert()}
      now={NOW}
    />,
  );
  const stats = screen.getByRole("list", { name: "Station counts" });
  const boxes = within(stats).getAllByRole("listitem");
  expect(boxes.map((b) => b.textContent)).toEqual(["Bikes3", "E-bikes1", "Docks16/19"]);
  await screen.findByRole("img");
});

test("a station that never reported says so", async () => {
  render(<StationDetail station={makeStation({ last_reported: null })} alert={null} now={NOW} />);
  expect(screen.getByText("Never reported")).toBeInTheDocument();
  await screen.findByRole("img");
});

test("note input and Acknowledge share one row", async () => {
  render(<StationDetail station={station} alert={makeAlert()} now={NOW} />);
  const note = screen.getByLabelText("Note");
  expect(note.tagName).toBe("INPUT");
  const button = screen.getByRole("button", { name: "Acknowledge" });
  expect(note.parentElement).toBe(button.parentElement);
  await screen.findByRole("img");
});

test("history failure shows a plain error line", async () => {
  getHistory.mockRejectedValue(new Error("GET failed: 500"));
  render(<StationDetail station={station} alert={makeAlert()} now={NOW} />);
  expect(await screen.findByText("Couldn't load history.")).toBeInTheDocument();
});

test("Acknowledge posts the note and shows acknowledged state; shows an error on 409", async () => {
  postAck.mockResolvedValueOnce(
    makeAlert({ acknowledged_at: "2026-11-28T11:59:00.000Z", note: "truck en route" }),
  );
  const { unmount } = render(<StationDetail station={station} alert={makeAlert()} now={NOW} />);

  const note = screen.getByLabelText("Note");
  expect(note).toHaveAttribute("maxLength", "500");
  fireEvent.change(note, { target: { value: "truck en route" } });
  fireEvent.click(screen.getByRole("button", { name: "Acknowledge" }));

  expect(await screen.findByText("Acknowledged 1 min ago")).toBeInTheDocument();
  expect(screen.getByText("truck en route")).toBeInTheDocument();
  expect(postAck).toHaveBeenCalledWith(1, "truck en route");
  expect(screen.queryByRole("button", { name: "Acknowledge" })).toBeNull();
  unmount();

  postAck.mockRejectedValueOnce(new Error("POST /api/exceptions/2/ack failed: 409"));
  render(<StationDetail station={station} alert={makeAlert({ id: 2 })} now={NOW} />);
  fireEvent.click(screen.getByRole("button", { name: "Acknowledge" }));
  expect(await screen.findByText("This alert already closed.")).toBeInTheDocument();
});

test("other ack failures ask to try again and keep the form", async () => {
  postAck.mockRejectedValueOnce(new Error("POST /api/exceptions/1/ack failed: 500"));
  render(<StationDetail station={station} alert={makeAlert()} now={NOW} />);
  fireEvent.click(screen.getByRole("button", { name: "Acknowledge" }));
  expect(await screen.findByText("Couldn't acknowledge — try again.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Acknowledge" })).toBeEnabled();
});

test("an alert already acknowledged (e.g. via the WS ack message) shows that state", async () => {
  render(
    <StationDetail
      station={station}
      alert={makeAlert({ acknowledged_at: "2026-11-28T11:57:00.000Z", note: "on it" })}
      now={NOW}
    />,
  );
  expect(screen.getByText("Acknowledged 3 min ago")).toBeInTheDocument();
  expect(screen.getByText("on it")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Acknowledge" })).toBeNull();
  await screen.findByRole("img");
});

test("a station with no alert shows counts and chart but no acknowledge controls", async () => {
  render(<StationDetail station={makeStation()} alert={null} now={NOW} />);
  expect(screen.getByText("No open alerts.")).toBeInTheDocument();
  expect(await screen.findByRole("img")).toBeInTheDocument();
  expect(screen.queryByLabelText("Note")).toBeNull();
  expect(screen.queryByRole("button", { name: "Acknowledge" })).toBeNull();
});

test("feed_stale alert (no station) shows reason and acknowledge, no chart", () => {
  render(
    <StationDetail
      station={null}
      alert={makeAlert({ kind: "feed_stale", station_id: null, name: null, reason: "feed 20 min old" })}
      now={NOW}
    />,
  );
  expect(screen.getByText("feed 20 min old")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Acknowledge" })).toBeInTheDocument();
  expect(getHistory).not.toHaveBeenCalled();
});

test("refetches history when a new poll lands while the station stays selected", async () => {
  const props = { station, alert: makeAlert(), now: NOW };
  const { rerender } = render(<StationDetail {...props} polledAt="2026-11-28T11:55:00.000Z" />);
  expect(await screen.findByRole("img", { name: "Bikes over the last 6 hours: 8 → 0" })).toBeInTheDocument();
  expect(getHistory).toHaveBeenCalledTimes(1);

  getHistory.mockResolvedValueOnce({
    station_id: "A1",
    points: [
      { t: "2026-11-28T06:00:00.000Z", bikes: 8, docks: 12 },
      { t: "2026-11-28T12:00:00.000Z", bikes: 3, docks: 17 },
    ],
  });
  rerender(<StationDetail {...props} polledAt="2026-11-28T12:00:00.000Z" />);
  // The old chart stays up while the new history loads (no "loading…" flash).
  expect(screen.queryByText("loading…")).toBeNull();
  expect(
    await screen.findByRole("img", { name: "Bikes over the last 6 hours: 8 → 3" }),
  ).toBeInTheDocument();
  expect(getHistory).toHaveBeenCalledTimes(2);

  // Same poll again: no refetch.
  await act(async () => {
    rerender(<StationDetail {...props} polledAt="2026-11-28T12:00:00.000Z" />);
  });
  expect(getHistory).toHaveBeenCalledTimes(2);
});
