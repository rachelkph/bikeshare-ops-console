// BASE_URL is read from VITE_API_BASE at module load time, so each test
// needs a fresh module instance after stubbing the env var.

import { afterEach, beforeEach, expect, test, vi } from "vitest";

async function loadApi(): Promise<typeof import("./api")> {
  vi.resetModules();
  return import("./api");
}

function okJsonResponse(body: unknown): Response {
  return { ok: true, status: 200, json: async () => body } as unknown as Response;
}

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn());
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

test("a single trailing slash on VITE_API_BASE doesn't produce a double slash", async () => {
  vi.stubEnv("VITE_API_BASE", "https://host/");
  vi.mocked(fetch).mockResolvedValue(okJsonResponse({}));
  const { getLive } = await loadApi();

  await getLive();

  expect(fetch).toHaveBeenCalledWith("https://host/api/stations/live");
});

test("multiple trailing slashes on VITE_API_BASE are all stripped", async () => {
  vi.stubEnv("VITE_API_BASE", "https://host///");
  vi.mocked(fetch).mockResolvedValue(okJsonResponse({}));
  const { getLive } = await loadApi();

  await getLive();

  expect(fetch).toHaveBeenCalledWith("https://host/api/stations/live");
});

test("no trailing slash on VITE_API_BASE is left unchanged", async () => {
  vi.stubEnv("VITE_API_BASE", "https://host");
  vi.mocked(fetch).mockResolvedValue(okJsonResponse({}));
  const { getLive } = await loadApi();

  await getLive();

  expect(fetch).toHaveBeenCalledWith("https://host/api/stations/live");
});

test("an empty VITE_API_BASE still produces a path-only request", async () => {
  vi.stubEnv("VITE_API_BASE", "");
  vi.mocked(fetch).mockResolvedValue(okJsonResponse({}));
  const { getLive } = await loadApi();

  await getLive();

  expect(fetch).toHaveBeenCalledWith("/api/stations/live");
});
