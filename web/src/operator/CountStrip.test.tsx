import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import CountStrip from "./CountStrip";

const counts = { ok: 2400, empty: 31, full: 12, draining: 5, stale: 8, inactive: 40 };

test("CountStrip shows counts and toggles a filter on click", () => {
  const onToggle = vi.fn();
  const { rerender } = render(<CountStrip counts={counts} filter={null} onToggle={onToggle} />);

  const empty = screen.getByRole("button", { name: /empty\s*31/i });
  expect(empty).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByRole("button", { name: /ok\s*2,400/i })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /inactive\s*40/i })).toBeInTheDocument();
  expect(screen.getByText(/showing all/i)).toBeInTheDocument();

  fireEvent.click(empty);
  expect(onToggle).toHaveBeenCalledWith("empty");

  rerender(<CountStrip counts={counts} filter="empty" onToggle={onToggle} />);
  expect(screen.getByRole("button", { name: /empty\s*31/i })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getByText(/showing empty only/i)).toBeInTheDocument();
});

test("tiles appear in operator priority order", () => {
  render(<CountStrip counts={counts} filter={null} onToggle={() => {}} />);
  const labels = screen.getAllByRole("button").map((b) => b.getAttribute("data-state"));
  expect(labels).toEqual(["empty", "full", "draining", "stale", "ok", "inactive"]);
});
