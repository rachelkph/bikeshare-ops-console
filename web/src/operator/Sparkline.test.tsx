import { render, screen } from "@testing-library/react";
import { describe, expect, test } from "vitest";
import Sparkline, { sparklineGeometry } from "./Sparkline";

const points = [
  { t: "2026-11-28T06:00:00.000Z", bikes: 20, docks: 0 },
  { t: "2026-11-28T09:00:00.000Z", bikes: 10, docks: 10 },
  { t: "2026-11-28T12:00:00.000Z", bikes: 0, docks: 20 },
];

describe("sparklineGeometry", () => {
  test("Sparkline scales points to capacity and draws an endpoint", () => {
    // width 300, height 48, pad 3 → y = 3 + (1 - bikes/capacity) * 42
    const g = sparklineGeometry(points, 20, 300, 48);
    expect(g).not.toBeNull();
    // step line: hold each value until the next point, then step
    expect(g!.line).toBe("M0,3 H150 V24 H300 V45");
    expect(g!.area).toBe("M0,3 H150 V24 H300 V45 V48 H0 Z");
    expect(g!.end).toEqual({ x: 300, y: 45 });
  });

  test("falls back to the max point when capacity is null", () => {
    const g = sparklineGeometry(
      [
        { t: "2026-11-28T06:00:00.000Z", bikes: 4, docks: 0 },
        { t: "2026-11-28T12:00:00.000Z", bikes: 2, docks: 0 },
      ],
      null,
      300,
      48,
    );
    expect(g!.line).toBe("M0,3 H300 V24");
  });

  test("a single point sits at the right edge", () => {
    const g = sparklineGeometry([points[0]], 20, 300, 48);
    expect(g!.end).toEqual({ x: 300, y: 3 });
  });

  test("no points → null", () => {
    expect(sparklineGeometry([], 20, 300, 48)).toBeNull();
  });
});

test("Sparkline renders an accessible title and an endpoint dot", () => {
  render(<Sparkline points={points} capacity={20} />);
  const svg = screen.getByRole("img", { name: "Bikes over the last 6 hours: 20 → 0" });
  expect(svg).toHaveAttribute("width", "100%");
  expect(svg.querySelector("[data-part='end']")).not.toBeNull();
});

test("Sparkline with no points says so", () => {
  render(<Sparkline points={[]} capacity={20} />);
  expect(screen.getByText("No readings in the last 6 hours.")).toBeInTheDocument();
});
