import type { Alert, Station } from "../api";

export const NOW = "2026-11-28T12:00:00.000Z";

export function makeStation(overrides: Partial<Station> = {}): Station {
  return {
    station_id: "A1",
    name: "Station A",
    lat: 40.73,
    lon: -73.97,
    capacity: 20,
    bikes: 5,
    ebikes: 1,
    docks: 15,
    is_installed: true,
    is_renting: true,
    is_returning: true,
    last_reported: "2026-11-28T11:58:00.000Z",
    state: "ok",
    ...overrides,
  };
}

export function makeAlert(overrides: Partial<Alert> = {}): Alert {
  return {
    id: 1,
    station_id: "A1",
    name: "Station A",
    kind: "empty",
    severity: 3,
    opened_at: "2026-11-28T11:48:00.000Z",
    acknowledged_at: null,
    note: null,
    reason: "0 bikes for 12 min while renting",
    ...overrides,
  };
}
