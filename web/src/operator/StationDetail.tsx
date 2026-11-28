// Why a station needs help: reason, counts, data age, a 6 h chart, and
// (when it has an open alert) a note box with Acknowledge.

import { useEffect, useRef, useState } from "react";
import { getHistory, postAck, type Alert, type HistoryPoint, type Station } from "../api";
import { ago } from "../format";
import { ackErrorMessage } from "./model";
import Sparkline from "./Sparkline";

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
}

function AckControls({ alert, now }: AckProps) {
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

  async function submit() {
    setPosting(true);
    setError(null);
    try {
      setResult(await postAck(alert.id, note));
    } catch (err) {
      setError(ackErrorMessage(err));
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
      <label htmlFor={noteId}>Note</label>
      <textarea
        id={noteId}
        maxLength={500}
        rows={2}
        value={note}
        onChange={(e) => setNote(e.target.value)}
        placeholder="Optional — e.g. truck en route"
      />
      <div className="ack-actions">
        <button type="submit" className="ack-button" disabled={posting}>
          Acknowledge
        </button>
        {error !== null ? (
          <span className="ack-error" role="status">
            {error}
          </span>
        ) : null}
      </div>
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
}

export default function StationDetail({
  station,
  alert,
  now,
  polledAt = null,
  showName = true,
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
          <p className="detail-counts">
            {`bikes ${station.bikes} · e-bikes ${station.ebikes} · docks ${station.docks} of ${station.capacity}`}
          </p>
          <p className="detail-age muted">
            {station.last_reported === null
              ? "never reported"
              : `reported ${ago(station.last_reported, now)}`}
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
      {alert !== null ? <AckControls key={alert.id} alert={alert} now={now} /> : null}
    </div>
  );
}
