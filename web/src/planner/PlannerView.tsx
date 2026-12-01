// The Planner tab, laid out like the Operator: the station map fills the
// stage, the track record floats on the left and the "Likely to run out"
// list on the right. Stations in the forecast get a dashed ring on the map.
// Both forecast endpoints are fetched again on every live poll. Below
// 900 px the panels stack under the map.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  getForecast,
  getTrackRecord,
  type ForecastItem,
  type ForecastResponse,
  type TrackRecord,
} from "../api";
import { useLive } from "../live";
import StationMap from "../operator/StationMap";
import ForecastList, { forecastKey } from "./ForecastList";
import TrackRecordCard from "./TrackRecord";

/**
 * The forecast and track record, loaded once per live poll (`pollKey`).
 * A failed load keeps whatever was shown before; `failed` only matters
 * while there's nothing to show. Responses from an older load are ignored.
 */
function usePlannerData(pollKey: string | null) {
  const [forecast, setForecast] = useState<ForecastResponse | null>(null);
  const [record, setRecord] = useState<TrackRecord | null>(null);
  const [forecastFailed, setForecastFailed] = useState(false);
  const [recordFailed, setRecordFailed] = useState(false);
  const loadId = useRef(0);

  const load = useCallback(() => {
    const id = ++loadId.current;
    const current = () => loadId.current === id;
    getForecast().then(
      (f) => {
        if (current()) {
          setForecast(f);
          setForecastFailed(false);
        }
      },
      () => current() && setForecastFailed(true),
    );
    getTrackRecord().then(
      (r) => {
        if (current()) {
          setRecord(r);
          setRecordFailed(false);
        }
      },
      () => current() && setRecordFailed(true),
    );
  }, []);

  useEffect(() => {
    load();
  }, [load, pollKey]);

  return { forecast, record, forecastFailed, recordFailed, retry: load };
}

export default function PlannerView() {
  const { state } = useLive();
  const { forecast, record, forecastFailed, recordFailed, retry } = usePlannerData(
    state.polledAt,
  );
  const [selectedKey, setSelectedKey] = useState<string | null>(null);

  const items = useMemo(() => forecast?.items ?? [], [forecast]);
  const rings = useMemo(
    () => items.map((i) => ({ stationId: i.station_id, kind: i.kind })),
    [items],
  );
  const selected = items.find((i) => forecastKey(i) === selectedKey) ?? null;

  const selectItem = useCallback((item: ForecastItem) => {
    const key = forecastKey(item);
    setSelectedKey((current) => (current === key ? null : key));
  }, []);

  // A dot with a ring opens its row; any other dot clears the selection.
  const selectStation = useCallback(
    (stationId: string) => {
      const item = items.find((i) => i.station_id === stationId);
      setSelectedKey(item === undefined ? null : forecastKey(item));
    },
    [items],
  );

  return (
    <section className="planner stage">
      <div className="stage-map">
        <StationMap
          stations={state.stations}
          selectedStationId={selected?.station_id ?? null}
          onSelect={selectStation}
          rings={rings}
        />
      </div>

      <div className="float-left">
        <TrackRecordCard record={record} failed={recordFailed} onRetry={retry} />
      </div>

      <ForecastList
        forecast={forecast}
        failed={forecastFailed}
        onRetry={retry}
        selectedKey={selected === null ? null : selectedKey}
        onSelect={selectItem}
      />
    </section>
  );
}
