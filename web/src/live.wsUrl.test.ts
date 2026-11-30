// VITE_API_BASE is an HTTPS origin in production (GitHub Pages talking to an
// HTTPS API host); the WebSocket URL derived from it must upgrade to wss,
// not fall back to the page's own protocol.

import { afterEach, describe, expect, test, vi } from "vitest";
import { wsUrl } from "./live";

describe("wsUrl", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  test("an https:// VITE_API_BASE resolves to a wss:// /api/ws URL", () => {
    vi.stubEnv("VITE_API_BASE", "https://api.example.com");

    expect(wsUrl()).toBe("wss://api.example.com/api/ws");
  });

  test("an http:// VITE_API_BASE resolves to a ws:// /api/ws URL", () => {
    vi.stubEnv("VITE_API_BASE", "http://127.0.0.1:8000");

    expect(wsUrl()).toBe("ws://127.0.0.1:8000/api/ws");
  });

  test("no VITE_API_BASE falls back to the current page's protocol and host", () => {
    vi.stubEnv("VITE_API_BASE", "");

    expect(wsUrl()).toBe(`${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/api/ws`);
  });
});
