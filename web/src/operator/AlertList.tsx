// The ranked queue of open alerts; the selected row expands in place.

import { useEffect } from "react";
import type { Alert, Station } from "../api";
import { KIND_LABEL, openFor } from "./model";
import StationDetail from "./StationDetail";

interface Props {
  alerts: Alert[];
  stationsById: Map<string, Station>;
  selectedAlertId: number | null;
  onSelect: (alert: Alert) => void;
  now: string;
  /** The live poll time, passed through to the expanded detail's chart. */
  polledAt?: string | null;
}

export default function AlertList({
  alerts,
  stationsById,
  selectedAlertId,
  onSelect,
  now,
  polledAt = null,
}: Props) {
  // A map click can select a row that is scrolled out of view.
  useEffect(() => {
    if (selectedAlertId === null) return;
    document.getElementById(`alert-row-${selectedAlertId}`)?.scrollIntoView?.({ block: "nearest" });
  }, [selectedAlertId]);

  if (alerts.length === 0) {
    return <p className="alert-empty muted">No open alerts.</p>;
  }
  return (
    <ol className="alert-list" aria-label="Open alerts">
      {alerts.map((alert) => {
        const expanded = alert.id === selectedAlertId;
        const station = alert.station_id === null ? null : (stationsById.get(alert.station_id) ?? null);
        const detailId = `alert-detail-${alert.id}`;
        return (
          <li key={alert.id} className={`alert-item${expanded ? " alert-item--open" : ""}`}>
            <button
              type="button"
              id={`alert-row-${alert.id}`}
              className="alert-row"
              aria-expanded={expanded}
              aria-controls={expanded ? detailId : undefined}
              onClick={() => onSelect(alert)}
            >
              <span className={`pill pill--${alert.kind}`}>{KIND_LABEL[alert.kind]}</span>
              <span className="alert-name">{alert.name ?? "Whole feed"}</span>
              <span className="alert-age muted">{openFor(alert.opened_at, now)}</span>
            </button>
            {expanded ? (
              <div id={detailId}>
                <StationDetail
                  station={station}
                  alert={alert}
                  now={now}
                  polledAt={polledAt}
                  showName={false}
                />
              </div>
            ) : null}
          </li>
        );
      })}
    </ol>
  );
}
