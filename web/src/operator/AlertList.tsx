// Open alerts grouped by kind (GROUP_ORDER), each group under a sticky
// header with its count; the selected row expands in place.

import { useEffect } from "react";
import type { Alert, Station } from "../api";
import { GROUP_ORDER, KIND_LABEL, openDuration } from "./model";
import StationDetail, { type DemoAck } from "./StationDetail";

interface Props {
  alerts: Alert[];
  stationsById: Map<string, Station>;
  selectedAlertId: number | null;
  onSelect: (alert: Alert) => void;
  now: string;
  /** The live poll time, passed through to the expanded detail's chart. */
  polledAt?: string | null;
  /** The admin bearer token; null means a visitor — acknowledging stays local. */
  token?: string | null;
  /** Demo acks recorded so far, keyed by alert id. */
  demoAcks?: Map<number, DemoAck>;
  /** Records a demo ack for an alert in the parent's (OperatorView's) state. */
  onDemoAck?: (alertId: number, note: string) => void;
  /** Called when the server says the admin token is no longer valid. */
  onExpire?: () => void;
}

export default function AlertList({
  alerts,
  stationsById,
  selectedAlertId,
  onSelect,
  now,
  polledAt = null,
  token = null,
  demoAcks,
  onDemoAck,
  onExpire,
}: Props) {
  // A map click can select a row that is scrolled out of view.
  useEffect(() => {
    if (selectedAlertId === null) return;
    document.getElementById(`alert-row-${selectedAlertId}`)?.scrollIntoView?.({ block: "nearest" });
  }, [selectedAlertId]);

  if (alerts.length === 0) {
    return <p className="alert-empty muted">No open alerts.</p>;
  }

  // Alerts arrive ranked; each group keeps that order.
  const groups = GROUP_ORDER.map((kind) => ({
    kind,
    items: alerts.filter((a) => a.kind === kind),
  })).filter((g) => g.items.length > 0);

  return (
    <div className="alert-list">
      {groups.map(({ kind, items }) => {
        const headingId = `alert-group-${kind}`;
        return (
          <section key={kind} className="alert-group" aria-labelledby={headingId}>
            <h3 id={headingId} className="alert-group-title">
              <span className={`kind-dot kind-dot--${kind}`} aria-hidden="true" />
              {KIND_LABEL[kind]} <span className="alert-group-count">{items.length}</span>
            </h3>
            <ol className="alert-group-list">
              {items.map((alert) => {
                const expanded = alert.id === selectedAlertId;
                const station =
                  alert.station_id === null ? null : (stationsById.get(alert.station_id) ?? null);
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
                      <span className={`kind-dot kind-dot--${alert.kind}`} aria-hidden="true" />
                      {/* The dot is decorative; name the kind for screen readers. */}
                      <span className="visually-hidden">{KIND_LABEL[alert.kind]}: </span>
                      <span className="alert-name">{alert.name ?? "Whole feed"}</span>
                      <span className="alert-age">{openDuration(alert.opened_at, now)}</span>
                    </button>
                    {expanded ? (
                      <div id={detailId}>
                        <StationDetail
                          station={station}
                          alert={alert}
                          now={now}
                          polledAt={polledAt}
                          showName={false}
                          token={token}
                          demoAck={demoAcks?.get(alert.id) ?? null}
                          onDemoAck={onDemoAck}
                          onExpire={onExpire}
                        />
                      </div>
                    ) : null}
                  </li>
                );
              })}
            </ol>
          </section>
        );
      })}
    </div>
  );
}
