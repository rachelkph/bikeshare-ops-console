// The Planner's right panel: stations likely to run out in the next 30
// minutes, grouped "Out of bikes" then "Out of docks" in the API's order
// (riskiest first). Each row leads with the chance it runs out, plus a rough
// time when the station usually loses bikes (or docks) fast enough to run
// out sooner than 30 min. A selected row opens in place with the reason and
// the current count.

import type { ForecastItem, ForecastKind, ForecastResponse } from "../api";
import { clockTime, formatPercent, groupForecast } from "./plannerModel";

const GROUPS: { kind: ForecastKind; title: string }[] = [
  { kind: "bikes", title: "Out of bikes" },
  { kind: "docks", title: "Out of docks" },
];

// Dot colors reuse the Operator's: red = out of bikes, amber = out of docks.
const DOT_CLASS: Record<ForecastKind, string> = {
  bikes: "kind-dot kind-dot--empty",
  docks: "kind-dot kind-dot--full",
};

/** Identifies one warning: a station could in principle appear once per kind. */
export function forecastKey(item: Pick<ForecastItem, "station_id" | "kind">): string {
  return `${item.station_id}:${item.kind}`;
}

/** "~N min", or null when the estimate is just the 30-minute horizon. */
function roughTime(item: ForecastItem): string | null {
  return item.eta_minutes < 30 ? `~${item.eta_minutes} min` : null;
}

function currentCount(item: ForecastItem): string | null {
  const n = item.kind === "bikes" ? item.bikes : item.docks;
  if (n === null) {
    return null;
  }
  const noun = item.kind === "bikes" ? (n === 1 ? "bike" : "bikes") : n === 1 ? "dock" : "docks";
  return `${n} ${noun} now`;
}

function ForecastRow({
  item,
  open,
  onSelect,
}: {
  item: ForecastItem;
  open: boolean;
  onSelect: (item: ForecastItem) => void;
}) {
  const count = currentCount(item);
  const time = roughTime(item);
  const detailId = `forecast-detail-${forecastKey(item)}`;
  return (
    <li className={open ? "alert-item alert-item--open" : "alert-item"}>
      <button
        type="button"
        className="alert-row"
        aria-expanded={open}
        aria-controls={open ? detailId : undefined}
        onClick={() => onSelect(item)}
      >
        <span className={DOT_CLASS[item.kind]} aria-hidden="true" />
        <span className="alert-name">{item.name}</span>
        <span className="fc-figure">
          <span className="fc-chance">{formatPercent(item.probability)} chance</span>
          {time !== null ? <span className="fc-eta">{time}</span> : null}
        </span>
      </button>
      {open ? (
        <div id={detailId} className="fc-detail">
          <p className="fc-reason">{item.reason}</p>
          {count !== null ? (
            <p className="fc-facts">
              <span>{count}</span>
            </p>
          ) : null}
        </div>
      ) : null}
    </li>
  );
}

function Message({ text, onRetry }: { text: string; onRetry?: () => void }) {
  return (
    <div className="planner-message">
      <p>{text}</p>
      {onRetry !== undefined ? (
        <button type="button" className="btn btn--ghost planner-retry" onClick={onRetry}>
          Try again
        </button>
      ) : null}
    </div>
  );
}

interface Props {
  forecast: ForecastResponse | null;
  /** The last load failed (any earlier forecast is still shown). */
  failed: boolean;
  onRetry: () => void;
  selectedKey: string | null;
  onSelect: (item: ForecastItem) => void;
}

function Body({ forecast, failed, onRetry, selectedKey, onSelect }: Props) {
  if (forecast === null) {
    return failed ? (
      <Message text="Couldn't load the forecast." onRetry={onRetry} />
    ) : (
      <Message text="Loading…" />
    );
  }
  if (forecast.status === "no_profile") {
    return <Message text="Forecast data hasn't been loaded yet." />;
  }
  if (forecast.status === "unavailable") {
    return <Message text="Forecast is temporarily unavailable." />;
  }
  if (forecast.items.length === 0) {
    return <Message text="No stations look likely to run out in the next 30 min." />;
  }
  const groups = groupForecast(forecast.items);
  return (
    <>
      {GROUPS.filter((g) => groups[g.kind].length > 0).map((g) => (
        <section key={g.kind} className="alert-group" aria-labelledby={`fc-group-${g.kind}`}>
          <h3 id={`fc-group-${g.kind}`} className="alert-group-title">
            {g.title}
            <span className="alert-group-count">{groups[g.kind].length}</span>
          </h3>
          <ul className="alert-group-list">
            {groups[g.kind].map((item) => (
              <ForecastRow
                key={forecastKey(item)}
                item={item}
                open={forecastKey(item) === selectedKey}
                onSelect={onSelect}
              />
            ))}
          </ul>
        </section>
      ))}
    </>
  );
}

/** "Updated 6:57", plus " · couldn't refresh" when the latest load failed. */
function updatedText(forecast: ForecastResponse | null, failed: boolean): string | null {
  if (forecast === null || forecast.made_at === null) {
    return null;
  }
  return `Updated ${clockTime(forecast.made_at)}${failed ? " · couldn't refresh" : ""}`;
}

export default function ForecastList(props: Props) {
  const updated = updatedText(props.forecast, props.failed);
  return (
    <aside className="panel float-right planner-list" aria-labelledby="fc-title">
      <div className="op-queue-title fc-head">
        <h2 id="fc-title" className="fc-title">
          Likely to run out
        </h2>
        <span className="fc-subtitle">next 30 min</span>
      </div>
      {updated !== null ? <p className="fc-updated">{updated}</p> : null}
      <div className="op-queue-body">
        <Body {...props} />
        <p className="fc-note">
          Stations that are already empty or full are on the{" "}
          <a href="#/operator">Operator tab</a>.
        </p>
      </div>
    </aside>
  );
}
