// The Planner's track record: how often a "will run out" warning came true,
// how often a station ran out with no warning, and the counts behind both
// (including what couldn't be checked, which is shown rather than dropped).

import type { TrackRecord, TrackRecordDay } from "../api";
import { dayLabel, formatCount, formatPercent, lastDays, weekdayInitial } from "./plannerModel";

const CHART_DAYS = 7;

interface Props {
  record: TrackRecord | null;
  /** The last load failed (and there's nothing to show instead). */
  failed: boolean;
  onRetry: () => void;
}

function barLabel(day: TrackRecordDay): string {
  return day.hit_rate === null || day.checked === 0
    ? `${dayLabel(day.date)}: nothing checked`
    : `${dayLabel(day.date)}: ${formatPercent(day.hit_rate)} of ${formatCount(day.checked)} checked`;
}

function DailyBars({ days }: { days: TrackRecordDay[] }) {
  return (
    <ol className="tr-bars" aria-label="Daily hit rate">
      {days.map((day) => (
        <li key={day.date} className="tr-bar" aria-label={barLabel(day)} title={barLabel(day)}>
          <span
            className={day.hit_rate === null ? "tr-bar-fill tr-bar-fill--none" : "tr-bar-fill"}
            style={{ height: `${Math.max(day.hit_rate ?? 0, 0.04) * 100}%` }}
          />
          <span className="tr-bar-day" aria-hidden="true">
            {weekdayInitial(day.date)}
          </span>
        </li>
      ))}
    </ol>
  );
}

function Body({ record, failed, onRetry }: Props) {
  if (record === null) {
    return failed ? (
      <div className="planner-message">
        <p>Couldn't load the track record.</p>
        <button type="button" className="btn btn--ghost planner-retry" onClick={onRetry}>
          Try again
        </button>
      </div>
    ) : (
      <p className="tr-sub">Loading…</p>
    );
  }

  if (record.source === "none") {
    return (
      <>
        <p className="tr-source">{record.label}</p>
        <p className="tr-sub">
          Once warnings have been checked against what actually happened, the hit rate shows here.
        </p>
      </>
    );
  }

  const days = lastDays(record.daily, CHART_DAYS);
  return (
    <>
      <p className="tr-source">{record.label}</p>
      {record.source === "backtest" ? (
        <p className="tr-switch">Live results replace this after 7 days of checked warnings.</p>
      ) : null}
      <p className="tr-hit">
        <span className="tr-big">
          {record.hit_rate === null ? "—" : formatPercent(record.hit_rate)}
        </span>
        <span className="tr-sub">of warnings came true</span>
      </p>
      {days.length > 0 ? <DailyBars days={days} /> : null}
      {record.checked !== null ? (
        <p className="tr-count">
          {formatCount(record.checked)} checked · {formatCount(record.unscored ?? 0)} couldn't be
          checked
        </p>
      ) : null}
      <div className="tr-miss">
        {record.miss_rate !== null ? (
          <p>Missed: {formatPercent(record.miss_rate)} ran out with no warning</p>
        ) : null}
        {record.events_unscored !== null ? (
          <p className="tr-count">
            {formatCount(record.events_unscored)} run-outs couldn't be checked
          </p>
        ) : null}
      </div>
    </>
  );
}

export default function TrackRecordCard(props: Props) {
  return (
    <section className="panel tr-card" aria-labelledby="tr-title">
      <h2 id="tr-title" className="tr-title">
        Track record
      </h2>
      <Body {...props} />
    </section>
  );
}
