// The Rider tab (the home page), map first: the station map fills the stage
// and one floating "My stations" panel shows the rider's saved stations,
// live. Read-only — no alerts, nothing to acknowledge. Saved stations live
// only in this browser (see riderModel); a first visit shows three labeled
// examples until the rider saves a station of their own.

import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import type { Station } from "../api";
import { ago } from "../format";
import { useLive } from "../live";
import StationMap, { type FlyPadding } from "../operator/StationMap";
import {
  LOW_THRESHOLD,
  exampleStations,
  formatDistance,
  loadSaved,
  nearby,
  riderStatus,
  storeSaved,
  type Saved,
} from "./riderModel";

const TICK_MS = 15_000;
const LABEL_MAX = 24;
// Clears the 380 px panel (plus its 16 px inset) on the left.
const FLY_PADDING: FlyPadding = { top: 40, bottom: 40, left: 420, right: 40 };

/** Re-renders every `ms` so relative times ("3 min ago") stay current. */
function useTick(ms: number): void {
  const [, setTick] = useState(0);
  useEffect(() => {
    const id = setInterval(() => setTick((t) => t + 1), ms);
    return () => clearInterval(id);
  }, [ms]);
}

/** Scrolls an element into view if the browser can (jsdom can't). */
function reveal(el: HTMLElement | null) {
  el?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
}

export default function RiderView() {
  const { state, connected } = useLive();
  useTick(TICK_MS);
  const now = new Date().toISOString();
  // null until the rider saves (or removes) something: a first visit.
  const [saved, setSaved] = useState<Saved[] | null>(loadSaved);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const byId = useMemo(
    () => new Map<string, Station>(state.stations.map((s) => [s.station_id, s])),
    [state.stations],
  );
  const examples = useMemo(() => exampleStations(state.stations), [state.stations]);
  const list = saved ?? examples;
  const showingExamples = saved === null && list.length > 0;

  const update = (next: Saved[]) => {
    setSaved(next);
    storeSaved(next);
  };
  const ownIds = new Set((saved ?? []).map((s) => s.id));
  const picked = selectedId !== null ? byId.get(selectedId) : undefined;
  const offerSave = picked !== undefined && !ownIds.has(picked.station_id);

  return (
    <section className="rider stage">
      <div className="stage-map">
        <StationMap
          stations={state.stations}
          selectedStationId={selectedId}
          onSelect={setSelectedId}
          flyPadding={FLY_PADDING}
        />
      </div>

      <div className="float-left rider-panel">
        <div className="panel rider-intro">
          <h2 className="op-title">My stations</h2>
          <p className="op-status">
            {!state.loaded ? (
              <span>Loading live data…</span>
            ) : state.polledAt === null ? (
              <span>Waiting for the first update.</span>
            ) : connected ? (
              <span className="op-live">Live · updated {ago(state.polledAt, now)}</span>
            ) : (
              <>
                <span>Updated {ago(state.polledAt, now)}</span>
                <span className="op-reconnecting">reconnecting…</span>
              </>
            )}
          </p>
          {showingExamples ? (
            <p className="rider-hint">
              These are examples. Tap any station on the map to save your own.
            </p>
          ) : null}
          {state.loaded && saved !== null && saved.length === 0 ? (
            <p className="rider-hint">Tap any station on the map to save it here.</p>
          ) : null}
        </div>

        {offerSave ? (
          <SaveCard
            key={picked.station_id}
            station={picked}
            onSave={(label) => {
              update([...(saved ?? []), { id: picked.station_id, label }]);
            }}
            onClose={() => setSelectedId(null)}
          />
        ) : null}

        {state.loaded
          ? list.map((item) => {
              const station = byId.get(item.id);
              const remove = item.example
                ? undefined
                : () => update((saved ?? []).filter((s) => s.id !== item.id));
              if (station === undefined) {
                // A saved station the feed no longer lists (removed or renamed).
                return remove === undefined ? null : (
                  <article key={item.id} className="panel rider-card" aria-label={item.label}>
                    <span className="rider-label">{item.label}</span>
                    <p className="rider-sub">This station isn't in the live feed right now.</p>
                    <div className="rider-foot">
                      <span />
                      <button
                        type="button"
                        className="rider-remove"
                        aria-label={`Remove ${item.label}`}
                        onClick={remove}
                      >
                        Remove
                      </button>
                    </div>
                  </article>
                );
              }
              return (
                <StationCard
                  key={item.id}
                  item={item}
                  station={station}
                  all={state.stations}
                  selected={selectedId === item.id}
                  now={now}
                  onSelect={setSelectedId}
                  onRemove={remove}
                />
              );
            })
          : null}
      </div>
    </section>
  );
}

function SaveCard({
  station,
  onSave,
  onClose,
}: {
  station: Station;
  onSave: (label: string) => void;
  onClose: () => void;
}) {
  const [label, setLabel] = useState("");
  const ref = useRef<HTMLFormElement | null>(null);
  useEffect(() => reveal(ref.current), []);
  const status = riderStatus(station);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    onSave(label.trim().slice(0, LABEL_MAX) || "Saved");
  };

  return (
    <form
      ref={ref}
      className="panel rider-card rider-save"
      aria-label={`Save ${station.name}`}
      onSubmit={submit}
    >
      <button type="button" className="detail-close" aria-label="Close" onClick={onClose}>
        ×
      </button>
      <p className="rider-label">Save this station</p>
      <p className="rider-name">{station.name}</p>
      <p className="rider-sub">
        {station.bikes} bikes · {station.docks} docks ·{" "}
        <span className={`rider-tone rider-tone--${status.tone}`}>{status.text}</span>
      </p>
      <div className="ack-actions">
        <input
          className="ack-input"
          aria-label="Label"
          value={label}
          maxLength={LABEL_MAX}
          onChange={(e) => setLabel(e.target.value)}
          placeholder="Label, e.g. Home"
        />
        <button type="submit" className="btn btn--primary ack-button">
          Save
        </button>
      </div>
    </form>
  );
}

function StationCard({
  item,
  station,
  all,
  selected,
  now,
  onSelect,
  onRemove,
}: {
  item: Saved;
  station: Station;
  all: Station[];
  selected: boolean;
  now: string;
  onSelect: (stationId: string) => void;
  onRemove: (() => void) | undefined;
}) {
  const ref = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (selected) {
      reveal(ref.current);
    }
  }, [selected]);

  const status = riderStatus(station);
  const need =
    station.bikes <= LOW_THRESHOLD ? "bikes" : station.docks <= LOW_THRESHOLD ? "docks" : null;
  const alternatives = need === null ? [] : nearby(station, all, need);
  const altTitle = need === "bikes" ? "Nearby with bikes" : "Nearby with open docks";

  return (
    <article
      ref={ref}
      className={`panel rider-card${selected ? " rider-card--selected" : ""}`}
      aria-label={item.label}
    >
      <button type="button" className="rider-head" onClick={() => onSelect(station.station_id)}>
        <span className="rider-label">{item.label}</span>
        <span className="rider-name">{station.name}</span>
      </button>

      <dl className="rider-nums">
        <div>
          <dt>bikes</dt>
          <dd>{station.bikes}</dd>
        </div>
        <div>
          <dt>e-bikes</dt>
          <dd>{station.ebikes}</dd>
        </div>
        <div>
          <dt>docks</dt>
          <dd>{station.docks}</dd>
        </div>
      </dl>

      <p className={`rider-status rider-tone rider-tone--${status.tone}`}>{status.text}</p>

      {alternatives.length > 0 ? (
        <div className="rider-alts">
          <p className="rider-alts-title" id={`alts-${station.station_id}`}>
            {altTitle}
          </p>
          <ul aria-labelledby={`alts-${station.station_id}`}>
            {alternatives.map(({ station: alt, meters }) => (
              <li key={alt.station_id}>
                <button
                  type="button"
                  className="rider-alt"
                  onClick={() => onSelect(alt.station_id)}
                >
                  <span className="rider-alt-name">{alt.name}</span>
                  <span className="rider-alt-meta">
                    {need === "bikes" ? `${alt.bikes} bikes` : `${alt.docks} docks`} ·{" "}
                    {formatDistance(meters)}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <div className="rider-foot">
        <span className="muted">
          {station.last_reported !== null
            ? `Reported ${ago(station.last_reported, now)}`
            : "Never reported"}
        </span>
        {onRemove !== undefined ? (
          <button
            type="button"
            className="rider-remove"
            aria-label={`Remove ${item.label}`}
            onClick={onRemove}
          >
            Remove
          </button>
        ) : null}
      </div>
    </article>
  );
}
