// The live data layer: a pure reducer over WebSocket/REST messages, plus the
// `useLive` hook that wires it to the opsconsole API.
//
// See "Decisions this plan fixes" in
// docs/superpowers/plans/2026-11-28-phase-1a-operator-console.md for the
// poll/ack message shapes this applies.

import { useCallback, useEffect, useRef, useState } from "react";
import {
  getAlerts,
  getLive,
  type Alert,
  type AckMessage,
  type PollMessage,
  type Station,
} from "./api";

export interface LiveState {
  polledAt: string | null;
  feedLastUpdated: string | null;
  stations: Station[];
  alerts: Alert[];
  loaded: boolean;
  /** From the server; the view warns once polledAt is older than this. */
  staleAfterMinutes: number | null;
}

export function initialLiveState(): LiveState {
  return {
    polledAt: null,
    feedLastUpdated: null,
    stations: [],
    alerts: [],
    loaded: false,
    staleAfterMinutes: null,
  };
}

/** Applies one server message to the live state. Pure, so it's tested directly. */
export function applyMessage(state: LiveState, msg: PollMessage | AckMessage): LiveState {
  if (msg.type === "poll") {
    return {
      polledAt: msg.polled_at,
      feedLastUpdated: msg.feed_last_updated,
      stations: msg.stations,
      alerts: msg.exceptions,
      loaded: true,
      staleAfterMinutes: msg.stale_after_minutes,
    };
  }
  return {
    ...state,
    alerts: state.alerts.map((a) => (a.id === msg.exception.id ? msg.exception : a)),
  };
}

/** Reconnect backoff schedule: 1,2,4,8,16,30,30,... seconds (as ms), by attempt number. */
export function nextDelay(attempt: number): number {
  return Math.min(2 ** attempt * 1000, 30_000);
}

/**
 * Folds a REST `getLive()` + `getAlerts()` response into `prev`, but only
 * when it is newer than what's already there. A WebSocket `poll` message
 * can land while a `refetch()` is still in flight; without this check the
 * REST response that arrives afterward would stomp newer WS-delivered data
 * with older data. Equal timestamps count as "not newer" (a no-op). `prev`
 * with no poll yet (`polledAt === null`) always accepts, including an
 * empty-database response (`live.polled_at === null`).
 */
export function mergeSnapshot(
  prev: LiveState,
  live: {
    polled_at: string | null;
    feed_last_updated: string | null;
    stations: Station[];
    stale_after_minutes: number;
  },
  alerts: Alert[],
): LiveState {
  if (prev.polledAt !== null) {
    if (live.polled_at === null) {
      return prev;
    }
    if (new Date(live.polled_at).getTime() <= new Date(prev.polledAt).getTime()) {
      return prev;
    }
  }
  return {
    polledAt: live.polled_at,
    feedLastUpdated: live.feed_last_updated,
    stations: live.stations,
    alerts,
    loaded: true,
    staleAfterMinutes: live.stale_after_minutes,
  };
}

/** Derives the `/api/ws` WebSocket URL from `VITE_API_BASE` (https -> wss, http -> ws). */
export function wsUrl(): string {
  const base = (import.meta.env.VITE_API_BASE as string | undefined) ?? "";
  if (base) {
    const resolved = new URL("/api/ws", base);
    resolved.protocol = resolved.protocol === "https:" ? "wss:" : "ws:";
    return resolved.toString();
  }
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${location.host}/api/ws`;
}

/**
 * Loads the live snapshot over REST, then keeps it current over `/api/ws`.
 *
 * On disconnect it reconnects with the `nextDelay` backoff, resetting the
 * attempt counter after a successful open. Because polls can be missed
 * while disconnected, every reconnect (not the first connect) re-fetches
 * REST. After React commits a state built from a WebSocket `poll` message,
 * it tells the server `{"type":"rendered","polled_at"}` (once per
 * polled_at) so poll-to-render latency can be measured. REST loads and
 * refetches never ack: they would record latencies for polls this client
 * was never pushed.
 */
export function useLive(): { state: LiveState; connected: boolean } {
  const [state, setState] = useState<LiveState>(initialLiveState);
  const [connected, setConnected] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);
  const attemptRef = useRef(0);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const everConnectedRef = useRef(false);
  const stoppedRef = useRef(false);
  // polled_at of the last WS poll message applied, and of the last one acked.
  const wsPolledAtRef = useRef<string | null>(null);
  const ackedRef = useRef<string | null>(null);

  const refetch = useCallback(async () => {
    const [live, alertsResp] = await Promise.all([getLive(), getAlerts()]);
    setState((prev) => mergeSnapshot(prev, live, alertsResp.exceptions));
  }, []);

  const connect = useCallback(() => {
    if (stoppedRef.current) {
      return;
    }
    const ws = new WebSocket(wsUrl());
    wsRef.current = ws;

    // Each handler is tied to this socket's own identity (`wsRef.current
    // !== ws`), not just the shared `stoppedRef`. Under <StrictMode>,
    // React mounts this effect, cleans it up, then mounts it again on the
    // same refs; if the first (stale) socket's `onclose` arrives after the
    // remount already opened a new one, `stoppedRef` alone can't tell them
    // apart — it would flip `connected` back to false and schedule a
    // needless third socket even though the new one is live.
    ws.onopen = () => {
      if (wsRef.current !== ws) {
        return;
      }
      attemptRef.current = 0;
      setConnected(true);
      if (everConnectedRef.current) {
        // A reconnect: recover any polls missed while disconnected.
        refetch().catch(() => {});
      }
      everConnectedRef.current = true;
    };

    ws.onmessage = (event) => {
      if (wsRef.current !== ws) {
        return;
      }
      const msg = JSON.parse(event.data as string) as PollMessage | AckMessage;
      if (msg.type === "poll") {
        wsPolledAtRef.current = msg.polled_at;
      }
      setState((prev) => applyMessage(prev, msg));
    };

    ws.onclose = () => {
      if (wsRef.current !== ws) {
        return;
      }
      setConnected(false);
      if (stoppedRef.current) {
        return;
      }
      const delay = nextDelay(attemptRef.current);
      attemptRef.current += 1;
      timerRef.current = setTimeout(connect, delay);
    };

    ws.onerror = () => {
      if (wsRef.current !== ws) {
        return;
      }
      ws.close();
    };
  }, [refetch]);

  useEffect(() => {
    stoppedRef.current = false;
    refetch().catch(() => {});
    connect();
    return () => {
      stoppedRef.current = true;
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
      }
      wsRef.current?.close();
    };
    // Runs once per mount: `connect`/`refetch` close over refs, not state.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Runs after every commit of a new state (not just a new polledAt, so a
  // WS poll equal to what REST already showed is still acked once).
  useEffect(() => {
    const polledAt = state.polledAt;
    if (polledAt === null || polledAt !== wsPolledAtRef.current || polledAt === ackedRef.current) {
      return;
    }
    const ws = wsRef.current;
    if (ws !== null && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "rendered", polled_at: polledAt }));
      ackedRef.current = polledAt;
    }
  }, [state]);

  return { state, connected };
}
