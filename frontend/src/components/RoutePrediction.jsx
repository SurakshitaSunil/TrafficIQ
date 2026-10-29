const MAX_CARDS = 3; // lead post first (backend order), then other same-day reports

function timeAgo(iso) {
  const hours = (Date.now() - Date.parse(iso)) / 3600000;
  if (!(hours >= 0)) return null;
  if (hours < 1) return `${Math.max(1, Math.round(hours * 60))} min ago`;
  if (hours < 24) return `${hours.toFixed(1)} hours ago`;
  const days = Math.floor(hours / 24);
  return `${days} day${days > 1 ? "s" : ""} ago`;
}

function SourceIcon({ type }) {
  const advisory = type === "twitter" || type === "btp_advisory";
  return (
    <span className={`source-card__icon${advisory ? " source-card__icon--advisory" : ""}`} aria-hidden="true">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        {advisory ? (
          <>
            <path d="M3 11v2a1 1 0 0 0 1 1h3l5 4V6L7 10H4a1 1 0 0 0-1 1z" />
            <path d="M16 9a3 3 0 0 1 0 6M19 6a7 7 0 0 1 0 12" />
          </>
        ) : (
          <>
            <rect x="3" y="5" width="18" height="14" rx="2" />
            <path d="M7 9h10M7 13h6" />
          </>
        )}
      </svg>
    </span>
  );
}

// the whole card is the link to the original post; its text is shown once, in full
function SourceCard({ event }) {
  const ago = event.published_at ? timeAgo(event.published_at) : null;
  const body = (
    <>
      <div className="source-card__head">
        <SourceIcon type={event.source_type} />
        <span className="source-card__label">{event.source_label}</span>
        {ago && <span className="source-card__time">{ago}</span>}
      </div>
      <p className="source-card__text">{event.text ?? event.title}</p>
      {event.url && (
        <span className="source-card__open">
          {event.source_type === "twitter" ? "View original post on X" : "Read the full article"} ↗
        </span>
      )}
    </>
  );
  return event.url ? (
    <a className="source-card source-card--link" href={event.url} target="_blank" rel="noopener noreferrer">
      {body}
    </a>
  ) : (
    <div className="source-card">{body}</div>
  );
}

const CONFIDENCE_LABELS = {
  low: "Low confidence",
  medium: "Medium confidence",
  high: "High confidence",
  "n/a": "No events",
};

const CONGESTION_LABELS = {
  low: "Low congestion",
  moderate: "Moderate congestion",
  high: "High congestion",
};

// "n/a" isn't a safe CSS class-name suffix — map to a plain token for styling only;
// CONFIDENCE_LABELS above still carries the real display text.
const CONFIDENCE_CLASS = { low: "low", medium: "medium", high: "high", "n/a": "na" };

function prettyDate(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
}

// shown instead of a prediction when the date is outside what the app can predict for
function DateNotice({ date, range, problem }) {
  const allowed = range.min
    ? `Pick a date from ${prettyDate(range.min)} (when data collection began) to ${prettyDate(range.max)}.`
    : `Pick a date up to ${prettyDate(range.max)}.`;
  const reason = {
    empty: "Pick a date to see the prediction.",
    past: `No prediction for ${prettyDate(date)}: that's before TrafficIQ started collecting traffic data, so it's outside the range it can predict for.`,
    future: `No prediction for ${prettyDate(date)}: that's too far ahead. TrafficIQ predicts up to ${range.daysAhead} days out, from the traffic patterns it has collected, so this date is outside the range it can predict for.`,
  }[problem.kind];
  return (
    <p className="route-prediction__notice" role="alert">
      {reason} {problem.kind !== "empty" && allowed}
    </p>
  );
}

// date/hour and the fetched prediction live in DashboardPage, so RouteNavigation's map
// colour always matches the numbers shown here.
export default function RoutePrediction({
  routeName, date, hour, onDateChange, onHourChange, prediction, error, dateRange, dateProblem,
}) {
  if (!routeName) return null;

  return (
    <div className="panel route-prediction">
      <div className="panel__header">
        <h2>Predicted travel time</h2>
      </div>
      <div className="route-prediction__controls">
        <label className="field">
          Date
          <input
            type="date"
            value={date}
            min={dateRange.min ?? undefined}
            max={dateRange.max}
            aria-invalid={dateProblem ? "true" : undefined}
            onChange={(e) => onDateChange(e.target.value)}
          />
        </label>
        <label className="field">
          Hour
          <select value={hour} onChange={(e) => onHourChange(Number(e.target.value))}>
            {Array.from({ length: 24 }, (_, h) => (
              <option key={h} value={h}>
                {String(h).padStart(2, "0")}:00
              </option>
            ))}
          </select>
        </label>
      </div>

      {dateProblem && <DateNotice date={date} range={dateRange} problem={dateProblem} />}

      {error && <p className="route-prediction__error">Prediction unavailable: {error}</p>}

      {!dateProblem && !error && !prediction && <p>Loading prediction…</p>}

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

          <section className="why">
            <h3 className="why__title">Why this prediction</h3>
            <p className="why__summary">{prediction.explanation}</p>
            {prediction.historical_average_duration_minutes != null && (
              <p className="why__usual">
                Usually about {Math.round(prediction.historical_average_duration_minutes)} min at this time on a{" "}
                {prediction.is_weekend ? "weekend" : "weekday"}.
              </p>
            )}
            {prediction.matched_events.slice(0, MAX_CARDS).map((ev) => (
              <SourceCard key={ev.id} event={ev} />
            ))}
            {prediction.matched_events.length > MAX_CARDS && (
              <p className="why__more">
                +{prediction.matched_events.length - MAX_CARDS} more report
                {prediction.matched_events.length - MAX_CARDS > 1 ? "s" : ""} earlier the same day
              </p>
            )}
          </section>

          {prediction.alternate_suggestion && (
            // same congestion_level as the map's line colour (backend guarantees the
            // suggested hour's level is strictly lower than the requested one)
            <p className="route-prediction__suggestion">
              {CONGESTION_LABELS[prediction.congestion_level]} expected — consider leaving around{" "}
              {String(prediction.alternate_suggestion.hour).padStart(2, "0")}:00 instead (
              {CONGESTION_LABELS[prediction.alternate_suggestion.congestion_level].toLowerCase()},{" "}
              {prediction.alternate_suggestion.predicted_duration_minutes} min vs{" "}
              {prediction.adjusted_duration_minutes ?? prediction.predicted_duration_minutes} min)
            </p>
          )}
        </div>
      )}
    </div>
  );
}
