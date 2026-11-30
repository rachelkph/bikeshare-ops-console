import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, test, vi } from "vitest";
import App from "./App";
import * as api from "./api";
import { signOut } from "./auth";

vi.mock("./api", async () => {
  const actual = await vi.importActual<typeof api>("./api");
  return {
    ...actual,
    login: vi.fn(),
    checkToken: vi.fn(),
  };
});

const login = vi.mocked(api.login);

const FOOTER =
  "Uses publicly available bikeshare data; not affiliated with or endorsed by Citi Bike or Lyft.";

function setHash(hash: string) {
  act(() => {
    window.location.hash = hash;
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
}

afterEach(() => {
  cleanup();
  window.location.hash = "";
  localStorage.clear();
  sessionStorage.clear();
  signOut();
  vi.clearAllMocks();
  delete document.documentElement.dataset.theme;
});

describe("App", () => {
  test("footer shows not-affiliated line and Admin button", () => {
    for (const hash of ["#/", "#/operator", "#/planner"]) {
      setHash(hash);
      render(<App />);
      expect(screen.getByText(FOOTER)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Admin" })).toBeInTheDocument();
      cleanup();
    }
  });

  test("signing in shows the admin chip; signing out clears it", async () => {
    login.mockResolvedValueOnce({ token: "tok-1", expires_at: "2026-11-29T00:00:00.000Z" });
    render(<App />);

    expect(screen.queryByText("Signed in as admin")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Admin" }));
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByText("Signed in as admin")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(login).toHaveBeenCalledWith("secret");

    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(screen.queryByText("Signed in as admin")).toBeNull();
  });

  test("top bar shows the brand and pill tabs", () => {
    render(<App />);
    expect(screen.getByRole("heading", { level: 1, name: "Bikeshare Ops" })).toBeInTheDocument();
    for (const label of ["Rider", "Operator", "Planner"]) {
      expect(screen.getByRole("link", { name: label })).toBeInTheDocument();
    }
  });

  test("App sets html data-theme and updates on toggle", () => {
    render(<App />);
    // jsdom has no matchMedia and nothing is stored, so the OS default is light.
    expect(document.documentElement.dataset.theme).toBe("light");

    fireEvent.click(screen.getByRole("button", { name: "Switch to dark mode" }));
    expect(document.documentElement.dataset.theme).toBe("dark");

    fireEvent.click(screen.getByRole("button", { name: "Switch to light mode" }));
    expect(document.documentElement.dataset.theme).toBe("light");
  });

  test("shows the Operator view at #/operator", () => {
    setHash("#/operator");
    render(<App />);
    expect(screen.getByRole("heading", { name: "Fleet status", level: 2 })).toBeInTheDocument();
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
    expect(screen.getByRole("link", { name: "Operator" })).not.toHaveAttribute("aria-current");
  });

  test("Planner shows coming-soon copy", () => {
    setHash("#/planner");
    render(<App />);
    expect(screen.getByRole("heading", { name: "Planner" })).toBeInTheDocument();
    expect(screen.getByText("Availability forecasts are coming soon.")).toBeInTheDocument();
    expect(
      screen.getByText(
        "This view will predict which stations will run empty or full in the next 15–60 minutes.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Planner" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });
});
