import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

type ThemeModule = typeof import("./theme");

/** A fresh copy of the module, so no in-memory choice leaks between tests. */
async function loadTheme(): Promise<ThemeModule> {
  vi.resetModules();
  return import("./theme");
}

function stubOsPrefersDark(dark: boolean) {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => ({
      matches: dark && query === "(prefers-color-scheme: dark)",
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  );
}

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe("theme", () => {
  test("theme defaults to OS preference", async () => {
    stubOsPrefersDark(true);
    expect((await loadTheme()).currentTheme()).toBe("dark");

    stubOsPrefersDark(false);
    expect((await loadTheme()).currentTheme()).toBe("light");
  });

  test("defaults to light when matchMedia is unavailable", async () => {
    vi.stubGlobal("matchMedia", undefined);
    expect((await loadTheme()).currentTheme()).toBe("light");
  });

  test("a stored choice wins over the OS preference", async () => {
    stubOsPrefersDark(true);
    localStorage.setItem("ops-theme", "light");
    expect((await loadTheme()).currentTheme()).toBe("light");
  });

  test("toggle flips and persists", async () => {
    stubOsPrefersDark(false);
    const theme = await loadTheme();

    theme.toggleTheme();
    expect(theme.currentTheme()).toBe("dark");
    expect(localStorage.getItem("ops-theme")).toBe("dark");

    theme.toggleTheme();
    expect(theme.currentTheme()).toBe("light");
    expect(localStorage.getItem("ops-theme")).toBe("light");

    // A new page view reads the saved choice back.
    theme.toggleTheme();
    expect((await loadTheme()).currentTheme()).toBe("dark");
  });

  test("theme works when storage throws", async () => {
    stubOsPrefersDark(false);
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    const theme = await loadTheme();

    expect(theme.currentTheme()).toBe("light");
    expect(() => theme.toggleTheme()).not.toThrow();
    expect(theme.currentTheme()).toBe("dark");
    theme.toggleTheme();
    expect(theme.currentTheme()).toBe("light");
  });
});
