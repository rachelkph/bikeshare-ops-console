// The Operator tab (layout "C"): header with data age, count strip, then the
// map (left) and the ranked alert queue (right) with the selected alert
// expanded in place.

import { useCallback, useEffect, useMemo, useState } from "react";
import type { Alert, State, Station } from "../api";
import { ago, countByState, sortAlerts } from "../format";
import { useLive } from "../live";
import AlertList from "./AlertList";
import CountStrip from "./CountStrip";
import { filterAlerts, filterStations, hasFeedStale, topAlertFor } from "./model";
import StationDetail from "./StationDetail";
import StationMap from "./StationMap";

const TICK_MS = 15_000;

/** Re-renders every `ms` so relative times ("3 min ago") stay current. */
function useTick(ms: number): void {
  const [, setTick] = useState(0);
  useEffect(() => {
    const id = setInterval(() => setTick((t) => t + 1), ms);
    return () => clearInterval(id);
  }, [ms]);
}

interface Selection {
  stationId: string | null;
  alertId: number | null;
}

const NONE: Selection = { stationId: null, alertId: null };

export default function OperatorView() {
  const { state, connected } = useLive();
  useTick(TICK_MS);
  const now = new Date().toISOString();
  const [filter, setFilter] = useState<State | null>(null);
  const [selection, setSelection] = useState<Selection>(NONE);

  const counts = useMemo(() => countByState(state.stations), [state.stations]);
  const sortedAlerts = useMemo(() => sortAlerts(state.alerts), [state.alerts]);
  const visibleAlerts = useMemo(() => filterAlerts(sortedAlerts, filter), [sortedAlerts, filter]);
  const visibleStations = useMemo(
    () => filterStations(state.stations, filter),
    [state.stations, filter],
  );
  const stationsById = useMemo(
    () => new Map<string, Station>(state.stations.map((s) => [s.station_id, s])),
    [state.stations],
  );

  const toggleFilter = useCallback((s: State) => {
    setFilter((current) => (current === s ? null : s));
  }, []);

  const selectAlert = useCallback((alert: Alert) => {
    setSelection((current) =>
      current.alertId === alert.id ? NONE : { stationId: alert.station_id, alertId: alert.id },
    );
  }, []);

  const selectStation = useCallback(
    (stationId: string) => {
      // Prefer an alert the list is currently showing, so its row expands.
      const alert = topAlertFor(visibleAlerts, stationId) ?? topAlertFor(state.alerts, stationId);
      setSelection({ stationId, alertId: alert?.id ?? null });
    },
    [visibleAlerts, state.alerts],
  );

  if (!state.loaded) {
    return (
      <section className="operator">
        <h2 className="op-title">Operator</h2>
        <p className="muted">Loading…</p>
      </section>
    );
  }

  const rowShown = visibleAlerts.some((a) => a.id === selection.alertId);
  const cardStation =
    !rowShown && selection.stationId !== null ? stationsById.get(selection.stationId) : undefined;
  const cardAlert =
    cardStation === undefined
      ? null
      : (state.alerts.find((a) => a.id === selection.alertId) ??
        topAlertFor(state.alerts, cardStation.station_id) ??
        null);

  return (
    <section className="operator">
      <div className="op-header">
        <h2 className="op-title">Operator</h2>
        <p className="op-status">
          {state.polledAt === null ? (
            <span>Waiting for first poll — the console fills in once the poller runs.</span>
          ) : (
            <span>updated {ago(state.polledAt, now)}</span>
          )}
          {!connected ? <span className="op-reconnecting">reconnecting…</span> : null}
        </p>
      </div>

      {hasFeedStale(state.alerts) ? (
        <div className="op-banner" role="alert">
          Feed not updating — last feed update {ago(state.feedLastUpdated, now)}. Station data may be
          out of date.
        </div>
      ) : null}

      <CountStrip counts={counts} filter={filter} onToggle={toggleFilter} />

      <div className="op-body">
        <div className="op-map">
          <StationMap
            stations={visibleStations}
            selectedStationId={selection.stationId}
            onSelect={selectStation}
          />
        </div>
        <div className="op-queue">
          <h3 className="op-queue-title">
            Needs attention <span className="muted">({visibleAlerts.length})</span>
          </h3>
          {cardStation !== undefined ? (
            <section className="detail-card" aria-label={cardStation.name}>
              <button
                type="button"
                className="detail-close"
                aria-label="Close station detail"
                onClick={() => setSelection(NONE)}
              >
                ×
              </button>
              <StationDetail station={cardStation} alert={cardAlert} now={now} />
            </section>
          ) : null}
          <AlertList
            alerts={visibleAlerts}
            stationsById={stationsById}
            selectedAlertId={selection.alertId}
            onSelect={selectAlert}
            now={now}
          />
        </div>
      </div>
    </section>
  );
}
