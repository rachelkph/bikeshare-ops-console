// One tile per station state with its count; a tile toggles the filter.

import type { State } from "../api";

const TILES: { state: State; label: string }[] = [
  { state: "empty", label: "empty" },
  { state: "full", label: "full" },
  { state: "draining", label: "draining" },
  { state: "stale", label: "stale" },
  { state: "ok", label: "ok" },
  { state: "inactive", label: "inactive" },
];

interface Props {
  counts: Record<State, number>;
  filter: State | null;
  onToggle: (state: State) => void;
}

export default function CountStrip({ counts, filter, onToggle }: Props) {
  return (
    <section className="panel count-strip" aria-label="Stations by state">
      <div className="count-tiles">
        {TILES.map(({ state, label }) => (
          <button
            key={state}
            type="button"
            data-state={state}
            className={`count-tile count-tile--${state}`}
            aria-pressed={filter === state}
            onClick={() => onToggle(state)}
          >
            <span className="count-tile-label">{label}</span>{" "}
            <span className="count-tile-value">{counts[state].toLocaleString("en-US")}</span>
          </button>
        ))}
      </div>
      <p className="count-filter muted">
        {filter === null ? "Showing all" : `Showing ${filter} only — click the tile again to clear`}
      </p>
    </section>
  );
}
