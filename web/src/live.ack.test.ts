// The `rendered` ack measures poll-to-render latency, so it must be sent
// only after applying a WebSocket `poll` message — never for the initial
// REST load or a post-reconnect refetch — and only once per polled_at.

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
  sent: unknown[] = [];
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;

  constructor(public url: string) {
    FakeWebSocket.instances.push(this);
  }

  send(data: string): void {
    this.sent.push(JSON.parse(data));
  }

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

  deliver(msg: unknown): void {
    this.onmessage?.({ data: JSON.stringify(msg) });
  }
}

const P0 = "2026-11-28T12:00:00+00:00";
const P1 = "2026-11-28T12:05:00+00:00";
const P2 = "2026-11-28T12:10:00+00:00";

function pollMessage(polledAt: string) {
  return {
    type: "poll",
    polled_at: polledAt,
    feed_last_updated: polledAt,
    stations: [],
    stale_after_minutes: 15,
    exceptions: [],
  };
}

describe("useLive rendered acks", () => {
  let originalWebSocket: typeof WebSocket;
  let originalFetch: typeof fetch;
  let livePolledAt: string;
  let releaseFetch: () => void;

  beforeEach(() => {
    vi.useFakeTimers();
    FakeWebSocket.instances = [];
    originalWebSocket = globalThis.WebSocket;
    originalFetch = globalThis.fetch;
    globalThis.WebSocket = FakeWebSocket as unknown as typeof WebSocket;
    livePolledAt = P0;
    let gate = Promise.resolve();
    releaseFetch = () => {};
    gate = new Promise<void>((resolve) => {
      releaseFetch = resolve;
    });
    globalThis.fetch = vi.fn(async (input: string | URL | Request) => {
      await gate;
      const url = String(input);
      const body = url.includes("/exceptions")
        ? { exceptions: [] }
        : {
            polled_at: livePolledAt,
            feed_last_updated: livePolledAt,
            stations: [],
            stale_after_minutes: 15,
          };
      return new Response(JSON.stringify(body), { status: 200 });
    }) as unknown as typeof fetch;
  });

  afterEach(() => {
    globalThis.WebSocket = originalWebSocket;
    globalThis.fetch = originalFetch;
    vi.useRealTimers();
  });

  test("no ack after the REST load; one ack per WS poll; none after a reconnect refetch", async () => {
    const { result } = renderHook(() => useLive());
    const [ws] = FakeWebSocket.instances;
    act(() => ws.triggerOpen());

    // The initial REST load lands while the socket is open: no ack.
    await act(async () => {
      releaseFetch();
      await vi.runOnlyPendingTimersAsync();
    });
    expect(result.current.state.polledAt).toBe(P0);
    expect(ws.sent).toEqual([]);

    // A WS poll: exactly one ack, after it is applied.
    act(() => ws.deliver(pollMessage(P1)));
    expect(result.current.state.polledAt).toBe(P1);
    expect(ws.sent).toEqual([{ type: "rendered", polled_at: P1 }]);

    // The same poll again (and an unrelated ack message): no duplicate.
    act(() => ws.deliver(pollMessage(P1)));
    act(() =>
      ws.deliver({
        type: "ack",
        exception: {
          id: 1, station_id: null, name: null, kind: "feed_stale", severity: 4,
          opened_at: P0, acknowledged_at: P1, note: null, reason: "x",
        },
      }),
    );
    expect(ws.sent).toEqual([{ type: "rendered", polled_at: P1 }]);

    // Reconnect: the refetch brings a newer poll over REST — no ack for it.
    livePolledAt = P2;
    act(() => ws.triggerClose());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    const ws2 = FakeWebSocket.instances[1];
    await act(async () => {
      ws2.triggerOpen();
      await vi.runOnlyPendingTimersAsync();
    });
    expect(result.current.state.polledAt).toBe(P2);
    expect(ws2.sent).toEqual([]);
  });
});
