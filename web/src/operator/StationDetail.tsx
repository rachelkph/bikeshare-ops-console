// Why a station needs help: the server's reason, stat boxes, data age, a
// 6 h chart, and (when it has an open alert) a note box with Acknowledge.

import { useEffect, useRef, useState } from "react";
import { HttpError, getHistory, postAck, type Alert, type HistoryPoint, type Station } from "../api";
import { ago } from "../format";
import { ackErrorMessage } from "./model";
import Sparkline from "./Sparkline";

/** A visitor's local-only acknowledgment: never sent to the server. */
export interface DemoAck {
  acknowledgedAt: string;
  note: string;
}

type HistoryState =
  | { status: "loading" }
  | { status: "error" }
  | { status: "ready"; points: HistoryPoint[] };

/**
 * The station's 6 h history, refetched whenever `polledAt` (the live poll
 * time) changes so the chart stays current while the station stays
 * selected. A refetch for the same station keeps showing the old points
 * until the new ones arrive.
 */
function useHistory(stationId: string | null, polledAt: string | null): HistoryState | null {
  const [history, setHistory] = useState<HistoryState | null>(null);
  const shownFor = useRef<string | null>(null);
  useEffect(() => {
    if (stationId === null) {
      shownFor.current = null;
      setHistory(null);
      return;
    }
    let cancelled = false;
    if (shownFor.current !== stationId) {
      shownFor.current = stationId;
      setHistory({ status: "loading" });
    }
    getHistory(stationId, 6).then(
      (h) => {
        if (!cancelled) setHistory({ status: "ready", points: h.points });
      },
      () => {
        if (!cancelled) setHistory({ status: "error" });
      },
    );
    return () => {
      cancelled = true;
    };
  }, [stationId, polledAt]);
  return history;
}

interface AckProps {
  alert: Alert;
  now: string;
  /** The admin bearer token; null means a visitor — acknowledging stays local. */
  token: string | null;
  /** This alert's demo ack, if a visitor already acknowledged it locally. */
  demoAck: DemoAck | null;
  /** Records a demo ack for this alert in the parent's (OperatorView's) state. */
  onDemoAck: (alertId: number, note: string) => void;
  /** Called when the server says the admin token is no longer valid. */
  onExpire: () => void;
}

function AckControls({ alert, now, token, demoAck, onDemoAck, onExpire }: AckProps) {
  const [note, setNote] = useState("");
  const [posting, setPosting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<Alert | null>(null);

  // The live alert wins once it carries an ack (the WS ack message updates it).
  const acked = alert.acknowledged_at !== null ? alert : result;
  if (acked !== null && acked.acknowledged_at !== null) {
    return (
      <div className="ack-done">
        <p>Acknowledged {ago(acked.acknowledged_at, now)}</p>
        {acked.note ? <p className="ack-note">{acked.note}</p> : null}
      </div>
    );
  }

  // A demo ack never reaches the server, but it sticks locally until reload,
  // even once a later poll brings back the same still-open alert.
  if (demoAck !== null) {
    return (
      <div className="ack-done">
        <p>Acknowledged {ago(demoAck.acknowledgedAt, now)}</p>
        {demoAck.note ? <p className="ack-note">{demoAck.note}</p> : null}
        <p className="muted">Demo: your acknowledgments aren't saved</p>
      </div>
    );
  }

  async function submit() {
    setPosting(true);
    setError(null);
    if (token === null) {
      // Visitor, not signed in: acknowledge locally only.
      onDemoAck(alert.id, note);
      setPosting(false);
      return;
    }
    try {
      setResult(await postAck(alert.id, note, token));
    } catch (err) {
      if (err instanceof HttpError && err.status === 401) {
        onExpire();
        setError("Session expired — sign in again");
      } else {
        setError(ackErrorMessage(err));
      }
    } finally {
      setPosting(false);
    }
  }

  const noteId = `ack-note-${alert.id}`;
  return (
    <form
      className="ack-form"
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      <label htmlFor={noteId} className="visually-hidden">
        Note
      </label>
      <div className="ack-actions">
        <input
          id={noteId}
          className="ack-input"
          maxLength={500}
          value={note}
          onChange={(e) => setNote(e.target.value)}
          placeholder="Add a note (optional)"
          autoComplete="off"
        />
        <button type="submit" className="btn btn--primary ack-button" disabled={posting}>
          Acknowledge
        </button>
      </div>
      {error !== null ? (
        <p className="ack-error" role="status">
          {error}
        </p>
      ) : null}
    </form>
  );
}

interface Props {
  station: Station | null;
  alert: Alert | null;
  now: string;
  /** The live poll time: the chart runs up to it, and history refetches when it changes. */
  polledAt?: string | null;
  /** Off inside an alert row, whose button already names the station. */
  showName?: boolean;
  /** The admin bearer token; null (the default) means a visitor — demo mode. */
  token?: string | null;
  /** This alert's demo ack, if a visitor already acknowledged it locally. */
  demoAck?: DemoAck | null;
  /** Records a demo ack for `alert.id` in the parent's state. */
  onDemoAck?: (alertId: number, note: string) => void;
  /** Called when the server says the admin token is no longer valid. */
  onExpire?: () => void;
}

export default function StationDetail({
  station,
  alert,
  now,
  polledAt = null,
  showName = true,
  token = null,
  demoAck = null,
  onDemoAck = () => {},
  onExpire = () => {},
}: Props) {
  const history = useHistory(station?.station_id ?? null, polledAt);

  return (
    <div className="station-detail">
      {showName ? (
        <h3 className="detail-name">{station?.name ?? alert?.name ?? "Whole feed"}</h3>
      ) : null}
      <p className="detail-reason">{alert !== null ? alert.reason : "No open alerts."}</p>
      {station !== null ? (
        <>
          <ul className="detail-stats" aria-label="Station counts">
            <li>
              <span className="detail-stat-label">Bikes</span>
              <span className="detail-stat-value">{station.bikes}</span>
            </li>
            <li>
              <span className="detail-stat-label">E-bikes</span>
              <span className="detail-stat-value">{station.ebikes}</span>
            </li>
            <li>
              <span className="detail-stat-label">Docks</span>
              <span className="detail-stat-value">
                {station.docks}
                <span className="detail-stat-of">/{station.capacity}</span>
              </span>
            </li>
          </ul>
          <p className="detail-age muted">
            {station.last_reported === null
              ? "Never reported"
              : `Reported ${ago(station.last_reported, now)} · last 6 h`}
          </p>
          <div className="detail-chart">
            {history === null || history.status === "loading" ? (
              <p className="muted">loading…</p>
            ) : history.status === "error" ? (
              <p className="muted">Couldn't load history.</p>
            ) : (
              <Sparkline points={history.points} capacity={station.capacity} now={polledAt} />
            )}
          </div>
        </>
      ) : null}
      {alert !== null ? (
        <AckControls
          key={alert.id}
          alert={alert}
          now={now}
          token={token}
          demoAck={demoAck}
          onDemoAck={onDemoAck}
          onExpire={onExpire}
        />
      ) : null}
    </div>
  );
}
