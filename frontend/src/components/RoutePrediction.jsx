import { useEffect, useState } from "react";
import { getRoutePrediction } from "../api/client.js";

function todayIso() {
  return new Date().toISOString().slice(0, 10);
}

const BUCKET_LABELS = {
  day_type_and_hour: "same day-type & hour",
  hour_only: "same hour, any day-type",
  route_average: "route-wide average",
};

const CONFIDENCE_LABELS = {
  low: "Low confidence",
  medium: "Medium confidence",
  high: "High confidence",
  "n/a": "No events",
};

// "n/a" isn't a safe CSS class-name suffix — map to a plain token for styling only;
// CONFIDENCE_LABELS above still carries the real display text.
const CONFIDENCE_CLASS = { low: "low", medium: "medium", high: "high", "n/a": "na" };

export default function RoutePrediction({ routeName }) {
  const [date, setDate] = useState(todayIso());
  const [hour, setHour] = useState(new Date().getHours());
  const [prediction, setPrediction] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!routeName) return;
    let cancelled = false;
    setPrediction(null);
    setError(null);
    getRoutePrediction(routeName, date, hour)
      .then((res) => !cancelled && setPrediction(res))
      .catch((err) => !cancelled && setError(err.message));
    return () => {
      cancelled = true;
    };
  }, [routeName, date, hour]);

  if (!routeName) return null;

  return (
    <div className="panel route-prediction">
      <div className="panel__header">
        <h2>Predicted travel time</h2>
      </div>
      <div className="route-prediction__controls">
        <label className="field">
          Date
          <input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
        </label>
        <label className="field">
          Hour
          <select value={hour} onChange={(e) => setHour(Number(e.target.value))}>
            {Array.from({ length: 24 }, (_, h) => (
              <option key={h} value={h}>
                {String(h).padStart(2, "0")}:00
              </option>
            ))}
          </select>
        </label>
      </div>

      {error && <p className="route-prediction__error">Prediction unavailable: {error}</p>}

      {!error && !prediction && <p>Loading prediction…</p>}

      {!error && prediction && (
        <div className="route-prediction__result">
          <div className="route-prediction__stat">
            <span className="route-prediction__value">{prediction.adjusted_speed_kmh ?? prediction.predicted_speed_kmh ?? "—"} km/h</span>
            <span className="route-prediction__label">predicted speed (event-adjusted)</span>
          </div>
          <div className="route-prediction__stat">
            <span className="route-prediction__value">
              {prediction.adjusted_duration_minutes ?? prediction.predicted_duration_minutes ?? "—"} min
            </span>
            <span className="route-prediction__label">predicted duration ({prediction.distance_km} km)</span>
          </div>
          <span
            className={`badge route-prediction__confidence-badge route-prediction__confidence-badge--${
              CONFIDENCE_CLASS[prediction.confidence] ?? "na"
            }`}
          >
            {CONFIDENCE_LABELS[prediction.confidence] ?? prediction.confidence}
          </span>

          <p className="route-prediction__explanation">
            {prediction.adjustment_pct > 0 ? `+${prediction.adjustment_pct}% — ` : ""}
            {prediction.explanation}
          </p>

          <p className="route-prediction__meta">
            Baseline (no events): {prediction.predicted_speed_kmh ?? "—"} km/h,{" "}
            {prediction.predicted_duration_minutes ?? "—"} min — {prediction.is_weekend ? "Weekend" : "Weekday"}, hour{" "}
            {prediction.hour}, based on {BUCKET_LABELS[prediction.bucket_level] ?? prediction.bucket_level} (n=
            {prediction.sample_size})
          </p>

          {prediction.alternate_suggestion && (
            <p className="route-prediction__suggestion">
              Congestion expected to be high — consider leaving around{" "}
              {String(prediction.alternate_suggestion.hour).padStart(2, "0")}:00 instead (
              {prediction.alternate_suggestion.predicted_speed_kmh} km/h vs{" "}
              {prediction.adjusted_speed_kmh ?? prediction.predicted_speed_kmh} km/h, +
              {prediction.alternate_suggestion.improvement_pct}%)
            </p>
          )}

          {prediction.matched_events.length > 0 && (
            <ul className="route-prediction__events">
              {prediction.matched_events.map((ev) => (
                <li key={ev.id}>
                  <a href={ev.url} target="_blank" rel="noreferrer">
                    {ev.title}
                  </a>
                  <span className="route-prediction__events-date">
                    {" "}
                    ({(ev.published_at || "").slice(0, 10)})
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
