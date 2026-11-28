import { render, screen } from "@testing-library/react";
import { describe, expect, test } from "vitest";
import Sparkline, { sparklineGeometry } from "./Sparkline";

const NOW_POLL = "2026-11-28T12:00:00.000Z";

const points = [
  { t: "2026-11-28T06:00:00.000Z", bikes: 20, docks: 0 },
  { t: "2026-11-28T09:00:00.000Z", bikes: 10, docks: 10 },
  { t: "2026-11-28T12:00:00.000Z", bikes: 0, docks: 20 },
];

describe("sparklineGeometry", () => {
  test("Sparkline scales points to capacity and draws an endpoint", () => {
    // width 300, height 48, pad 3 → y = 3 + (1 - bikes/capacity) * 42
    const g = sparklineGeometry(points, 20, 300, 48, NOW_POLL);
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
      NOW_POLL,
    );
    expect(g!.line).toBe("M0,3 H300 V24");
  });

  test("a single point holds its value until now", () => {
    const g = sparklineGeometry([points[0]], 20, 300, 48, NOW_POLL);
    expect(g!.line).toBe("M0,3 H300");
    expect(g!.end).toEqual({ x: 300, y: 3 });
  });

  test("x runs to now, so an old last change is drawn where it happened", () => {
    // 10 bikes held from the window start; dropped to 2 at 11:06, 54 min
    // before the 12:00 poll: the step sits 54/360 of the width from the
    // right edge, and 2 is carried flat to now.
    const g = sparklineGeometry(
      [
        { t: "2026-11-28T06:00:00.000Z", bikes: 10, docks: 10 },
        { t: "2026-11-28T11:06:00.000Z", bikes: 2, docks: 18 },
      ],
      20,
      300,
      48,
      NOW_POLL,
    );
    expect(g!.line).toBe("M0,24 H255 V40.8 H300");
    expect(g!.end).toEqual({ x: 300, y: 40.8 });
  });

  test("without an as-of point the line starts at the first change, not the left edge", () => {
    const g = sparklineGeometry(
      [{ t: "2026-11-28T09:00:00.000Z", bikes: 20, docks: 0 }],
      20,
      300,
      48,
      NOW_POLL,
    );
    expect(g!.line).toBe("M150,3 H300");
    expect(g!.area).toBe("M150,3 H300 V48 H150 Z");
  });

  test("no points → null", () => {
    expect(sparklineGeometry([], 20, 300, 48, NOW_POLL)).toBeNull();
  });
});

test("Sparkline renders an accessible title and an endpoint dot", () => {
  render(<Sparkline points={points} capacity={20} now={NOW_POLL} />);
  const svg = screen.getByRole("img", { name: "Bikes over the last 6 hours: 20 → 0" });
  expect(svg).toHaveAttribute("width", "100%");
  expect(svg.querySelector("[data-part='end']")).not.toBeNull();
});

test("Sparkline with no points says so", () => {
  render(<Sparkline points={[]} capacity={20} />);
  expect(screen.getByText("No readings in the last 6 hours.")).toBeInTheDocument();
});
