// Light/dark theme. Follows the OS until the visitor toggles; the choice is
// remembered in localStorage. When storage is unavailable (private browsing,
// blocked site data) the choice is kept in memory for this page view instead.
// App mirrors the current theme onto <html data-theme="…">.

import { useSyncExternalStore } from "react";

export type Theme = "light" | "dark";

const STORAGE_KEY = "ops-theme";
const DARK_QUERY = "(prefers-color-scheme: dark)";

const listeners = new Set<() => void>();
// Set only when the visitor's choice couldn't be saved.
let unsavedChoice: Theme | null = null;

function storedTheme(): Theme | null {
  try {
    const value = localStorage.getItem(STORAGE_KEY);
    return value === "light" || value === "dark" ? value : null;
  } catch {
    return null;
  }
}

function darkQuery(): MediaQueryList | null {
  return typeof window.matchMedia === "function" ? window.matchMedia(DARK_QUERY) : null;
}

function osTheme(): Theme {
  return darkQuery()?.matches ? "dark" : "light";
}

/** The visitor's choice if they made one, else the OS preference. */
export function currentTheme(): Theme {
  return unsavedChoice ?? storedTheme() ?? osTheme();
}

function notify(): void {
  listeners.forEach((listener) => listener());
}

export function toggleTheme(): void {
  const next: Theme = currentTheme() === "dark" ? "light" : "dark";
  try {
    localStorage.setItem(STORAGE_KEY, next);
    unsavedChoice = null;
  } catch {
    unsavedChoice = next;
  }
  notify();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  // Follow OS changes too; they only show while the visitor hasn't chosen.
  const query = darkQuery();
  query?.addEventListener?.("change", listener);
  return () => {
    listeners.delete(listener);
    query?.removeEventListener?.("change", listener);
  };
}

export function useTheme(): Theme {
  return useSyncExternalStore(subscribe, currentTheme);
}
