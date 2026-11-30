import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import * as api from "./api";

vi.mock("./api", () => ({
  login: vi.fn(),
  checkToken: vi.fn(),
}));

const login = vi.mocked(api.login);
const checkToken = vi.mocked(api.checkToken);

type AuthModule = typeof import("./auth");

/** A fresh copy of the module, so no in-memory token leaks between tests. */
async function loadAuth(): Promise<AuthModule> {
  vi.resetModules();
  return import("./auth");
}

beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.clearAllMocks();
  sessionStorage.clear();
});

describe("auth", () => {
  test("starts signed out when nothing is stored", async () => {
    const { useAdmin } = await loadAuth();
    const { result } = renderHook(() => useAdmin());
    expect(result.current.token).toBeNull();
  });

  test("signIn stores the token and updates every subscriber", async () => {
    login.mockResolvedValue({ token: "tok-1", expires_at: "2026-11-29T00:00:00Z" });
    const { useAdmin } = await loadAuth();
    const { result } = renderHook(() => useAdmin());

    await act(async () => {
      await result.current.signIn("secret");
    });

    expect(result.current.token).toBe("tok-1");
    expect(sessionStorage.getItem("ops-admin-token")).toBe("tok-1");
    expect(login).toHaveBeenCalledWith("secret");
  });

  test("a failed signIn leaves the token unset and propagates the error", async () => {
    login.mockRejectedValue(new Error("Wrong password"));
    const { useAdmin } = await loadAuth();
    const { result } = renderHook(() => useAdmin());

    await expect(result.current.signIn("wrong")).rejects.toThrow("Wrong password");
    expect(result.current.token).toBeNull();
    expect(sessionStorage.getItem("ops-admin-token")).toBeNull();
  });

  test("signOut and expire both clear the token and storage", async () => {
    login.mockResolvedValue({ token: "tok-1", expires_at: "x" });
    const { useAdmin } = await loadAuth();
    const { result } = renderHook(() => useAdmin());
    await act(async () => {
      await result.current.signIn("secret");
    });

    act(() => result.current.signOut());
    expect(result.current.token).toBeNull();
    expect(sessionStorage.getItem("ops-admin-token")).toBeNull();

    await act(async () => {
      await result.current.signIn("secret");
    });
    act(() => result.current.expire());
    expect(result.current.token).toBeNull();
    expect(sessionStorage.getItem("ops-admin-token")).toBeNull();
  });

  test("a stored token is kept while it still checks out", async () => {
    sessionStorage.setItem("ops-admin-token", "tok-old");
    checkToken.mockResolvedValue(true);
    const { useAdmin } = await loadAuth();
    const { result } = renderHook(() => useAdmin());

    // Shown optimistically before the check resolves.
    expect(result.current.token).toBe("tok-old");
    await waitFor(() => expect(checkToken).toHaveBeenCalledWith("tok-old"));
    expect(result.current.token).toBe("tok-old");
  });

  test("a stored token is dropped once it no longer checks out", async () => {
    sessionStorage.setItem("ops-admin-token", "tok-old");
    checkToken.mockResolvedValue(false);
    const { useAdmin } = await loadAuth();
    const { result } = renderHook(() => useAdmin());

    expect(result.current.token).toBe("tok-old");
    await waitFor(() => expect(result.current.token).toBeNull());
    expect(sessionStorage.getItem("ops-admin-token")).toBeNull();
  });

  test("a stored token survives a network error on the startup check", async () => {
    sessionStorage.setItem("ops-admin-token", "tok-old");
    checkToken.mockRejectedValue(new TypeError("Failed to fetch"));
    const { useAdmin } = await loadAuth();
    const { result } = renderHook(() => useAdmin());

    await waitFor(() => expect(checkToken).toHaveBeenCalledWith("tok-old"));
    // A network error says nothing about the token's validity -- keep it
    // rather than signing the visitor out.
    expect(result.current.token).toBe("tok-old");
    expect(sessionStorage.getItem("ops-admin-token")).toBe("tok-old");
  });

  test("a stale invalid-token result doesn't clobber a token set in the meantime", async () => {
    sessionStorage.setItem("ops-admin-token", "tok-old");
    let resolveCheck: (ok: boolean) => void = () => {};
    checkToken.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveCheck = resolve;
        }),
    );
    login.mockResolvedValue({ token: "tok-new", expires_at: "x" });
    const { useAdmin } = await loadAuth();
    const { result } = renderHook(() => useAdmin());
    expect(result.current.token).toBe("tok-old");

    // The visitor signs in to a brand new token before the startup check
    // (still in flight for the old one) resolves.
    await act(async () => {
      await result.current.signIn("secret");
    });
    expect(result.current.token).toBe("tok-new");

    // The stale check now comes back invalid for the *old* token -- it must
    // not clear the token that's current now.
    await act(async () => {
      resolveCheck(false);
    });
    expect(result.current.token).toBe("tok-new");
  });
});
