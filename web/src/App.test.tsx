import { act, render, screen, cleanup } from "@testing-library/react";
import { afterEach, describe, expect, test } from "vitest";
import App from "./App";

function setHash(hash: string) {
  act(() => {
    window.location.hash = hash;
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
}

afterEach(() => {
  cleanup();
  window.location.hash = "";
});

describe("App", () => {
  test("footer text is present on every route", () => {
    render(<App />);
    expect(
      screen.getByText(
        "Uses publicly available bikeshare data; not affiliated with or endorsed by Citi Bike or Lyft.",
      ),
    ).toBeInTheDocument();
  });

  test("shows the Operator view at #/operator", () => {
    setHash("#/operator");
    render(<App />);
    expect(screen.getByRole("heading", { name: /operator/i })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Operator" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  test("rider tab (#/) shows the in-progress placeholder", () => {
    setHash("#/");
    render(<App />);
    expect(screen.getByText("In progress — coming in a later phase.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Rider" })).toHaveAttribute("aria-current", "page");
  });

  test("planner tab (#/planner) shows the in-progress placeholder", () => {
    setHash("#/planner");
    render(<App />);
    expect(screen.getByText("In progress — coming in a later phase.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Planner" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });
});
