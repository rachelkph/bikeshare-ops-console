import { render, screen, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { TrackRecord } from "../api";
import TrackRecordCard from "./TrackRecord";

const BACKTEST: TrackRecord = {
  source: "backtest",
  label: "Tested on past data (Jun–Sep 2026)",
  hit_rate: 0.812,
  miss_rate: 0.091,
  checked: 1204,
  unscored: 37,
  events_unscored: 5,
  daily: [],
  threshold: 0.6,
};

const DAYS = [
  "2026-11-23",
  "2026-11-24",
  "2026-11-25",
  "2026-11-26",
  "2026-11-27",
  "2026-11-28",
  "2026-11-29",
  "2026-11-30",
];

const LIVE: TrackRecord = {
  ...BACKTEST,
  source: "live",
  label: "Last 7 days",
  hit_rate: 0.75,
  daily: DAYS.map((date, i) => ({ date, hit_rate: i === 7 ? null : 0.7, checked: i * 10 })),
};

test("track record shows backtest label and miss rate", () => {
  render(<TrackRecordCard record={BACKTEST} failed={false} onRetry={() => {}} />);
  const card = screen.getByRole("region", { name: "Track record" });
  expect(within(card).getByText("Tested on past data (Jun–Sep 2026)")).toBeInTheDocument();
  expect(within(card).getByText("81%")).toBeInTheDocument();
  expect(within(card).getByText("of warnings came true")).toBeInTheDocument();
  expect(within(card).getByText("Missed: 9% ran out with no warning")).toBeInTheDocument();
  // Unscored counts are shown, never dropped.
  expect(within(card).getByText("1,204 checked · 37 couldn't be checked")).toBeInTheDocument();
  expect(within(card).getByText("5 run-outs couldn't be checked")).toBeInTheDocument();
  // No daily data, no chart.
  expect(within(card).queryByRole("list", { name: /daily/i })).toBeNull();
  // Says when the live numbers take over.
  expect(
    within(card).getByText("Live results replace this after 7 days of checked warnings."),
  ).toBeInTheDocument();
});

test("track record shows live label and daily bars", () => {
  render(<TrackRecordCard record={LIVE} failed={false} onRetry={() => {}} />);
  const card = screen.getByRole("region", { name: "Track record" });
  expect(within(card).getByText("Last 7 days")).toBeInTheDocument();
  expect(within(card).getByText("75%")).toBeInTheDocument();
  expect(within(card).queryByText(/Live results replace this/)).toBeNull();
  const chart = within(card).getByRole("list", { name: "Daily hit rate" });
  const bars = within(chart).getAllByRole("listitem");
  // The window can touch 8 calendar dates; the chart shows the latest 7.
  expect(bars).toHaveLength(7);
  expect(bars[0]).toHaveAccessibleName("Tue Nov 24: 70% of 10 checked");
  expect(bars[6]).toHaveAccessibleName("Mon Nov 30: nothing checked");
});

test("no track record yet is a calm empty state", () => {
  render(
    <TrackRecordCard
      record={{
        source: "none",
        label: "No track record yet",
        hit_rate: null,
        miss_rate: null,
        checked: null,
        unscored: null,
        events_unscored: null,
        daily: [],
        threshold: null,
      }}
      failed={false}
      onRetry={() => {}}
    />,
  );
  const card = screen.getByRole("region", { name: "Track record" });
  expect(within(card).getByText("No track record yet")).toBeInTheDocument();
  expect(within(card).queryByText(/%/)).toBeNull();
  expect(within(card).queryByText(/null|NaN/)).toBeNull();
});

test("a failed load says so instead of rendering nothing", () => {
  render(<TrackRecordCard record={null} failed onRetry={() => {}} />);
  expect(screen.getByText("Couldn't load the track record.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
});
