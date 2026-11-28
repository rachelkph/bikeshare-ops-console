import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import AlertList from "./AlertList";
import { NOW, makeAlert, makeStation } from "../test/fixtures";

vi.mock("../api", () => ({
  getHistory: vi.fn(() => new Promise(() => {})),
  postAck: vi.fn(),
}));

const alerts = [
  makeAlert({ id: 1, name: "W 4 St", kind: "empty", reason: "0 bikes for 12 min while renting" }),
  makeAlert({ id: 2, station_id: "B2", name: "Broadway", kind: "full", reason: "0 docks for 15 min" }),
];
const stationsById = new Map([
  ["A1", makeStation({ station_id: "A1", name: "W 4 St" })],
  ["B2", makeStation({ station_id: "B2", name: "Broadway" })],
]);

test("AlertList expands the selected alert with its reason and Acknowledge", () => {
  const onSelect = vi.fn();
  const { rerender } = render(
    <AlertList alerts={alerts} stationsById={stationsById} selectedAlertId={null} onSelect={onSelect} now={NOW} />,
  );

  const row = screen.getByRole("button", { name: /full.*broadway.*open 12 min/i });
  expect(row).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByText("0 docks for 15 min")).toBeNull();

  fireEvent.click(row);
  expect(onSelect).toHaveBeenCalledWith(alerts[1]);

  rerender(
    <AlertList alerts={alerts} stationsById={stationsById} selectedAlertId={2} onSelect={onSelect} now={NOW} />,
  );
  expect(screen.getByRole("button", { name: /broadway/i })).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByText("0 docks for 15 min")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Acknowledge" })).toBeInTheDocument();
  // only the selected row expands
  expect(screen.queryByText("0 bikes for 12 min while renting")).toBeNull();
});

test("feed_stale rows read as the whole feed", () => {
  render(
    <AlertList
      alerts={[makeAlert({ id: 9, kind: "feed_stale", station_id: null, name: null })]}
      stationsById={stationsById}
      selectedAlertId={null}
      onSelect={() => {}}
      now={NOW}
    />,
  );
  expect(screen.getByRole("button", { name: /feed stale.*whole feed/i })).toBeInTheDocument();
});

test("empty list shows a calm message", () => {
  render(
    <AlertList alerts={[]} stationsById={stationsById} selectedAlertId={null} onSelect={() => {}} now={NOW} />,
  );
  expect(screen.getByText("No open alerts.")).toBeInTheDocument();
});
