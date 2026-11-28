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
}

export function initialLiveState(): LiveState {
  return {
    polledAt: null,
    feedLastUpdated: null,
    stations: [],
    alerts: [],
    loaded: false,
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

function wsUrl(): string {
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
 * REST. After each state update that sets `polledAt`, it tells the server
 * `{"type":"rendered","polled_at"}` so poll-to-render latency can be
 * measured.
 */
export function useLive(): { state: LiveState; connected: boolean } {
  const [state, setState] = useState<LiveState>(initialLiveState);
  const [connected, setConnected] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);
  const attemptRef = useRef(0);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const everConnectedRef = useRef(false);
  const stoppedRef = useRef(false);

  const refetch = useCallback(async () => {
    const [live, alertsResp] = await Promise.all([getLive(), getAlerts()]);
    setState({
      polledAt: live.polled_at,
      feedLastUpdated: live.feed_last_updated,
      stations: live.stations,
      alerts: alertsResp.exceptions,
      loaded: true,
    });
  }, []);

  const connect = useCallback(() => {
    if (stoppedRef.current) {
      return;
    }
    const ws = new WebSocket(wsUrl());
    wsRef.current = ws;

    ws.onopen = () => {
      attemptRef.current = 0;
      setConnected(true);
      if (everConnectedRef.current) {
        // A reconnect: recover any polls missed while disconnected.
        refetch().catch(() => {});
      }
      everConnectedRef.current = true;
    };

    ws.onmessage = (event) => {
      const msg = JSON.parse(event.data as string) as PollMessage | AckMessage;
      setState((prev) => applyMessage(prev, msg));
    };

    ws.onclose = () => {
      setConnected(false);
      if (stoppedRef.current) {
        return;
      }
      const delay = nextDelay(attemptRef.current);
      attemptRef.current += 1;
      timerRef.current = setTimeout(connect, delay);
    };

    ws.onerror = () => {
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

  useEffect(() => {
    if (state.polledAt === null) {
      return;
    }
    const ws = wsRef.current;
    if (ws !== null && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "rendered", polled_at: state.polledAt }));
    }
  }, [state.polledAt]);

  return { state, connected };
}
