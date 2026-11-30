// Admin sign-in state: a bearer token kept in sessionStorage (so it survives
// a reload but not a new tab) and mirrored in memory for when storage is
// unavailable (private browsing, blocked site data). `useAdmin` is the one
// hook components read it through; signIn/signOut/expire all notify
// subscribers so the top bar chip and the ack controls stay in sync.

import { useSyncExternalStore } from "react";
import { checkToken, login } from "./api";

const STORAGE_KEY = "ops-admin-token";

let token: string | null = null;
let initialized = false;
const listeners = new Set<() => void>();

function readStored(): string | null {
  try {
    return sessionStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}

function writeStored(value: string | null): void {
  try {
    if (value === null) {
      sessionStorage.removeItem(STORAGE_KEY);
    } else {
      sessionStorage.setItem(STORAGE_KEY, value);
    }
  } catch {
    // Storage unavailable; the token still lives in memory for this page view.
  }
}

function notify(): void {
  listeners.forEach((listener) => listener());
}

function setToken(next: string | null): void {
  token = next;
  writeStored(next);
  notify();
}

/** Runs once per page view: load any stored token, then drop it if it no longer checks out. */
function ensureInitialized(): void {
  if (initialized) return;
  initialized = true;
  const stored = readStored();
  if (stored === null) return;
  token = stored;
  checkToken(stored).then(
    (ok) => {
      if (!ok) setToken(null);
    },
    () => setToken(null),
  );
}

function getSnapshot(): string | null {
  return token;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export async function signIn(password: string): Promise<void> {
  const { token: newToken } = await login(password);
  setToken(newToken);
}

export function signOut(): void {
  setToken(null);
}

/** Drops the token after the server rejects it (e.g. a 401 on an ack). */
export function expire(): void {
  setToken(null);
}

export interface UseAdmin {
  token: string | null;
  signIn(password: string): Promise<void>;
  signOut(): void;
  expire(): void;
}

export function useAdmin(): UseAdmin {
  ensureInitialized();
  const current = useSyncExternalStore(subscribe, getSnapshot);
  return { token: current, signIn, signOut, expire };
}
