// Regression test for a StrictMode double-invoke bug: React 18 StrictMode
// mounts the effect, cleans it up, then mounts it again on the same
// component instance (same refs). If a stale socket's `onclose` arrives
// after the remount has already opened a new one, a guard keyed only on a
// single shared "stopped" flag can't tell the stale socket apart from the
// live one — it flips `connected` back to false and schedules a needless
// reconnect (a third socket) even though the second socket is healthy.
// The fix ties each handler to the socket's own identity via `wsRef`.

import { StrictMode } from "react";
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { useLive } from "./live";

class FakeWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readyState = FakeWebSocket.CONNECTING;
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;

  constructor(public url: string) {
    FakeWebSocket.instances.push(this);
  }

  send(_data: string): void {
    // no-op; not exercised by this test
  }

  // A real `close()` doesn't synchronously fire `onclose` — the close
  // handshake (and the event) happens later, which is exactly the timing
  // this test needs to reproduce the stale-socket bug.
  close(): void {
    this.readyState = FakeWebSocket.CLOSING;
  }

  triggerOpen(): void {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.();
  }

  triggerClose(): void {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.();
  }
}

function emptyLiveResponse() {
  return { polled_at: null, feed_last_updated: null, stations: [] };
}

describe("useLive under StrictMode double-invoke", () => {
  let originalWebSocket: typeof WebSocket;
  let originalFetch: typeof fetch;

  beforeEach(() => {
    vi.useFakeTimers();
    FakeWebSocket.instances = [];
    originalWebSocket = globalThis.WebSocket;
    originalFetch = globalThis.fetch;
    globalThis.WebSocket = FakeWebSocket as unknown as typeof WebSocket;
    globalThis.fetch = vi.fn(async (input: string | URL | Request) => {
      const url = String(input);
      const body = url.includes("/exceptions") ? { exceptions: [] } : emptyLiveResponse();
      return new Response(JSON.stringify(body), { status: 200 });
    }) as unknown as typeof fetch;
  });

  afterEach(() => {
    globalThis.WebSocket = originalWebSocket;
    globalThis.fetch = originalFetch;
    vi.useRealTimers();
  });

  test("a late close from the stale first socket doesn't drop connected or open a third socket", async () => {
    const { result } = renderHook(() => useLive(), { wrapper: StrictMode });

    // Let the initial REST fetches (issued by both the first and the
    // StrictMode-replayed effect) settle.
    await act(async () => {
      await vi.runOnlyPendingTimersAsync();
    });

    // StrictMode's mount -> cleanup -> remount leaves two sockets: the
    // stale one the cleanup already called close() on, and the live one
    // from the remount.
    expect(FakeWebSocket.instances).toHaveLength(2);
    const [stale, live] = FakeWebSocket.instances;

    act(() => {
      live.triggerOpen();
    });
    expect(result.current.connected).toBe(true);

    // The stale socket's close event arrives late, after the remount.
    act(() => {
      stale.triggerClose();
    });

    expect(result.current.connected).toBe(true);
    expect(FakeWebSocket.instances).toHaveLength(2);

    // Give any (wrongly) scheduled reconnect timer a chance to fire.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });

    expect(FakeWebSocket.instances).toHaveLength(2);
  });
});
