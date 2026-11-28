// Inline-SVG step chart of a station's bikes over the last 6 hours.

import type { HistoryPoint } from "../api";

const VIEW_W = 300;
const VIEW_H = 48;
const PAD = 3;

export interface SparklineGeometry {
  line: string;
  area: string;
  end: { x: number; y: number };
}

function round(n: number): number {
  return Math.round(n * 100) / 100;
}

/**
 * Step-line geometry: each value holds until the next reading, then steps.
 * x spans first..last reading time; y is 0..capacity (or 0..max reading
 * when capacity is unknown), inset by PAD so the stroke isn't clipped.
 */
export function sparklineGeometry(
  points: HistoryPoint[],
  capacity: number | null,
  width: number,
  height: number,
): SparklineGeometry | null {
  if (points.length === 0) {
    return null;
  }
  const yMax = capacity && capacity > 0 ? capacity : Math.max(1, ...points.map((p) => p.bikes));
  const times = points.map((p) => new Date(p.t).getTime());
  const t0 = times[0];
  const span = times[times.length - 1] - t0;
  const x = (i: number) => (span === 0 ? width : round(((times[i] - t0) / span) * width));
  const y = (bikes: number) => {
    const clamped = Math.min(Math.max(bikes, 0), yMax);
    return round(PAD + (1 - clamped / yMax) * (height - 2 * PAD));
  };

  let line = `M${x(0)},${y(points[0].bikes)}`;
  for (let i = 1; i < points.length; i++) {
    line += ` H${x(i)} V${y(points[i].bikes)}`;
  }
  const last = points.length - 1;
  const end = { x: x(last), y: y(points[last].bikes) };
  if (points.length === 1) {
    line = `M${end.x},${end.y}`;
  }
  const area = `${line} V${height} H${x(0)} Z`;
  return { line, area, end };
}

interface Props {
  points: HistoryPoint[];
  capacity: number | null;
}

export default function Sparkline({ points, capacity }: Props) {
  const geometry = sparklineGeometry(points, capacity, VIEW_W, VIEW_H);
  if (geometry === null) {
    return <p className="muted">No readings in the last 6 hours.</p>;
  }
  const title = `Bikes over the last 6 hours: ${points[0].bikes} → ${points[points.length - 1].bikes}`;
  // preserveAspectRatio="none" stretches the chart to the panel width;
  // non-scaling strokes keep the line crisp and the endpoint (a zero-length
  // round-capped path) a true circle.
  return (
    <svg
      className="sparkline"
      role="img"
      aria-label={title}
      width="100%"
      height={VIEW_H}
      viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
      preserveAspectRatio="none"
    >
      <title>{title}</title>
      <path className="sparkline-area" d={geometry.area} />
      <path className="sparkline-line" d={geometry.line} vectorEffect="non-scaling-stroke" />
      <path
        className="sparkline-end"
        data-part="end"
        d={`M${geometry.end.x},${geometry.end.y} h0`}
        vectorEffect="non-scaling-stroke"
      />
    </svg>
  );
}
