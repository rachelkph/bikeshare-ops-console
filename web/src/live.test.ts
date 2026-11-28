import { describe, expect, test } from "vitest";
import { applyMessage, mergeSnapshot, nextDelay, type LiveState } from "./live";
import type { Alert, AckMessage, PollMessage, Station } from "./api";

function initialState(): LiveState {
  return {
    polledAt: null,
    feedLastUpdated: null,
    stations: [],
    alerts: [],
    loaded: false,
    staleAfterMinutes: null,
  };
}

const station: Station = {
  station_id: "A1",
  name: "Station A",
  lat: 40.7,
  lon: -74.0,
  capacity: 20,
  bikes: 3,
  ebikes: 1,
  docks: 16,
  is_installed: true,
  is_renting: true,
  is_returning: true,
  last_reported: "2026-11-28T11:59:00.000Z",
  state: "ok",
};

const alert: Alert = {
  id: 1,
  station_id: "A1",
  name: "Station A",
  kind: "empty",
  severity: 3,
  opened_at: "2026-11-28T11:00:00.000Z",
  acknowledged_at: null,
  note: null,
  reason: "0 bikes for 10 min while renting",
};

describe("applyMessage", () => {
  test("poll replaces stations and alerts and sets polledAt", () => {
    const pollMessage: PollMessage = {
      type: "poll",
      polled_at: "2026-11-28T12:00:00.000Z",
      feed_last_updated: "2026-11-28T11:58:00.000Z",
      stations: [station],
      stale_after_minutes: 15,
      exceptions: [alert],
    };

    const next = applyMessage(initialState(), pollMessage);

    expect(next).toEqual({
      polledAt: "2026-11-28T12:00:00.000Z",
      feedLastUpdated: "2026-11-28T11:58:00.000Z",
      stations: [station],
      alerts: [alert],
      loaded: true,
      staleAfterMinutes: 15,
    });
  });

  test("ack updates the one alert in place", () => {
    const otherAlert: Alert = { ...alert, id: 2, station_id: "B1" };
    const state: LiveState = {
      polledAt: "2026-11-28T12:00:00.000Z",
      feedLastUpdated: "2026-11-28T11:58:00.000Z",
      stations: [station],
      alerts: [alert, otherAlert],
      loaded: true,
      staleAfterMinutes: 15,
    };
    const acked: Alert = { ...alert, acknowledged_at: "2026-11-28T12:05:00.000Z", note: "fixed" };
    const ackMessage: AckMessage = { type: "ack", exception: acked };

    const next = applyMessage(state, ackMessage);

    expect(next.alerts).toEqual([acked, otherAlert]);
    // Everything else is untouched.
    expect(next.polledAt).toBe(state.polledAt);
    expect(next.stations).toBe(state.stations);
    expect(next.staleAfterMinutes).toBe(15);
  });
});

describe("nextDelay", () => {
  test("follows 1,2,4,8,16,30,30... capped at 30s", () => {
    expect([0, 1, 2, 3, 4, 5, 6].map(nextDelay)).toEqual([
      1000, 2000, 4000, 8000, 16000, 30000, 30000,
    ]);
  });
});

describe("mergeSnapshot", () => {
  const liveBody = {
    polled_at: "2026-11-28T12:00:00.000Z",
    feed_last_updated: "2026-11-28T11:58:00.000Z",
    stations: [station],
    stale_after_minutes: 20,
  };

  test("a snapshot older than or equal to the current polledAt is ignored", () => {
    const prev: LiveState = {
      polledAt: "2026-11-28T12:00:00.000Z",
      feedLastUpdated: "2026-11-28T11:58:00.000Z",
      stations: [],
      alerts: [],
      loaded: true,
      staleAfterMinutes: 15,
    };
    const older = { ...liveBody, polled_at: "2026-11-28T11:59:00.000Z" };

    expect(mergeSnapshot(prev, older, [alert])).toBe(prev);
    expect(mergeSnapshot(prev, liveBody, [alert])).toBe(prev); // equal timestamp too
  });

  test("a snapshot newer than the current polledAt is accepted", () => {
    const prev: LiveState = {
      polledAt: "2026-11-28T11:00:00.000Z",
      feedLastUpdated: "2026-11-28T10:58:00.000Z",
      stations: [],
      alerts: [],
      loaded: true,
      staleAfterMinutes: 15,
    };

    expect(mergeSnapshot(prev, liveBody, [alert])).toEqual({
      polledAt: "2026-11-28T12:00:00.000Z",
      feedLastUpdated: "2026-11-28T11:58:00.000Z",
      stations: [station],
      alerts: [alert],
      loaded: true,
      staleAfterMinutes: 20,
    });
  });

  test("a null prev.polledAt (nothing loaded yet) always accepts", () => {
    const prev = initialState();

    expect(mergeSnapshot(prev, liveBody, [alert])).toEqual({
      polledAt: "2026-11-28T12:00:00.000Z",
      feedLastUpdated: "2026-11-28T11:58:00.000Z",
      stations: [station],
      alerts: [alert],
      loaded: true,
      staleAfterMinutes: 20,
    });

    // Even an empty-database snapshot (polled_at null) is accepted when prev is null.
    const empty = { polled_at: null, feed_last_updated: null, stations: [], stale_after_minutes: 15 };
    expect(mergeSnapshot(prev, empty, [])).toEqual({
      polledAt: null,
      feedLastUpdated: null,
      stations: [],
      alerts: [],
      loaded: true,
      staleAfterMinutes: 15,
    });
  });
});
