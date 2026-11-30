// The Operator tab, map first: the station map fills the stage; a left
// column floats the status card, banners and count grid over it, and the
// right panel holds the grouped "Needs attention" queue with the selected
// alert expanded in place. Below 900 px the panels stack under the map.

import { useCallback, useEffect, useMemo, useState } from "react";
import type { Alert, State, Station } from "../api";
import { useAdmin } from "../auth";
import { ago, countByState, sortAlerts } from "../format";
import { useLive } from "../live";
import AlertList from "./AlertList";
import CountStrip from "./CountStrip";
import { filterAlerts, filterStations, hasFeedStale, topAlertFor } from "./model";
import StationDetail, { type DemoAck } from "./StationDetail";
import StationMap from "./StationMap";

const TICK_MS = 15_000;
// Used only if the server didn't send stale_after_minutes.
const DEFAULT_STALE_AFTER_MINUTES = 15;

/** Whether the last poll is older than the threshold (polls failing or the poller down). */
function pollsStopped(polledAt: string | null, staleAfterMinutes: number | null, now: string) {
  if (polledAt === null) {
    return false;
  }
  const limitMs = (staleAfterMinutes ?? DEFAULT_STALE_AFTER_MINUTES) * 60_000;
  return new Date(now).getTime() - new Date(polledAt).getTime() > limitMs;
}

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
  const { token, expire } = useAdmin();
  useTick(TICK_MS);
  const now = new Date().toISOString();
  const [filter, setFilter] = useState<State | null>(null);
  const [selection, setSelection] = useState<Selection>(NONE);
  // Visitor acknowledgments never reach the server; recorded here, keyed by
  // alert id, so they stick even once a later poll brings the same alert
  // back with acknowledged_at still null. Reset on reload.
  const [demoAcks, setDemoAcks] = useState<Map<number, DemoAck>>(new Map());

  const recordDemoAck = useCallback(
    (alertId: number, note: string) => {
      setDemoAcks((current) => {
        const next = new Map(current);
        next.set(alertId, { acknowledgedAt: now, note });
        return next;
      });
    },
    [now],
  );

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

  const rowShown = visibleAlerts.some((a) => a.id === selection.alertId);
  const cardStation =
    !rowShown && selection.stationId !== null ? stationsById.get(selection.stationId) : undefined;
  const cardAlert =
    cardStation === undefined
      ? null
      : (state.alerts.find((a) => a.id === selection.alertId) ??
        topAlertFor(state.alerts, cardStation.station_id) ??
        null);

  const map = (
    <div className="stage-map">
      <StationMap
        stations={visibleStations}
        selectedStationId={selection.stationId}
        onSelect={selectStation}
      />
    </div>
  );

  if (!state.loaded) {
    return (
      <section className="operator stage">
        {map}
        <div className="float-left">
          <div className="panel op-status-card">
            <h2 className="op-title">Fleet status</h2>
            <p className="op-status">Loading…</p>
          </div>
        </div>
      </section>
    );
  }

  return (
    <section className="operator stage">
      {map}

      <div className="float-left">
        <div className="panel op-status-card">
          <h2 className="op-title">Fleet status</h2>
          <p className="op-status">
            {state.polledAt === null ? (
              <span>Waiting for first poll — the console fills in once the poller runs.</span>
            ) : connected ? (
              <span className="op-live">Live · updated {ago(state.polledAt, now)}</span>
            ) : (
              <span>Updated {ago(state.polledAt, now)}</span>
            )}
            {!connected ? <span className="op-reconnecting">reconnecting…</span> : null}
          </p>
          <p className="op-total">
            <span className="op-total-value">{state.stations.length.toLocaleString("en-US")}</span>
            <span className="op-total-label">stations monitored</span>
          </p>
        </div>

        {/* Each banner's role="alert" node holds only fixed text; the age, which
            changes every tick, sits beside it so it isn't re-announced. */}
        {pollsStopped(state.polledAt, state.staleAfterMinutes, now) ? (
          <div className="panel op-banner">
            <span role="alert">Data not updating</span>
            <span> — last poll {ago(state.polledAt, now)}. The map and alerts may be out of date.</span>
          </div>
        ) : null}

        {hasFeedStale(state.alerts) ? (
          <div className="panel op-banner">
            <span role="alert">Feed not updating — station data may be out of date.</span>
            <span> Last feed update {ago(state.feedLastUpdated, now)}.</span>
          </div>
        ) : null}

        <CountStrip counts={counts} filter={filter} onToggle={toggleFilter} />
      </div>

      <aside className="panel float-right op-queue" aria-labelledby="op-queue-title">
        <h2 id="op-queue-title" className="op-queue-title">
          Needs attention <span className="op-queue-count">{visibleAlerts.length}</span>
        </h2>
        <div className="op-queue-body">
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
              <StationDetail
                station={cardStation}
                alert={cardAlert}
                now={now}
                polledAt={state.polledAt}
                token={token}
                demoAck={cardAlert === null ? null : demoAcks.get(cardAlert.id) ?? null}
                onDemoAck={recordDemoAck}
                onExpire={expire}
              />
            </section>
          ) : null}
          <AlertList
            alerts={visibleAlerts}
            stationsById={stationsById}
            selectedAlertId={selection.alertId}
            onSelect={selectAlert}
            now={now}
            polledAt={state.polledAt}
            token={token}
            demoAcks={demoAcks}
            onDemoAck={recordDemoAck}
            onExpire={expire}
          />
        </div>
      </aside>
    </section>
  );
}
