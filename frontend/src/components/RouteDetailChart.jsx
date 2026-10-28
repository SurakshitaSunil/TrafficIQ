import { useEffect, useState } from "react";
import { Line } from "react-chartjs-2";
import {
  Chart as ChartJS,
  LinearScale,
  PointElement,
  LineElement,
  Tooltip,
  Legend,
} from "chart.js";
import { getRouteHistory } from "../api/client.js";
import { cssVar } from "../theme/cssVar.js";

ChartJS.register(LinearScale, PointElement, LineElement, Tooltip, Legend);

const WINDOWS = [
  { label: "24h", hours: 24 },
  { label: "72h", hours: 72 },
  { label: "7d", hours: 24 * 7 },
];
const LOOKAHEAD_MS = 4.25 * 3600 * 1000; // Model A forecasts 4 h ahead; a little margin
const REFRESH_MS = 5 * 60 * 1000; // new readings arrive every ~20 min

const MODEL_LABELS = { model_a_dae: "Model A", historical_average: "historical average" };

// tick every N hours on whole local hours (a linear axis would otherwise pick odd minutes)
const TICK_HOURS = { 24: 3, 72: 12, 168: 24 };

function hourTicks(min, max, stepHours) {
  const t = new Date(min);
  t.setMinutes(0, 0, 0);
  while (t.getHours() % stepHours) t.setHours(t.getHours() + 1);
  const ticks = [];
  for (; t.getTime() <= max; t.setHours(t.getHours() + stepHours)) {
    if (t.getTime() >= min) ticks.push({ value: t.getTime() });
  }
  return ticks;
}

// short axis labels: the date at midnight, otherwise just the hour
function tickLabel(ms) {
  const d = new Date(ms);
  return d.getHours() === 0
    ? d.toLocaleDateString(undefined, { day: "numeric", month: "short" })
    : `${String(d.getHours()).padStart(2, "0")}:00`;
}

function formatTime(ms) {
  return new Date(ms).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

// Chart.js tooltips don't wrap, so the explanation is split into lines here
function wrap(text, width = 70) {
  const lines = [];
  let line = "";
  for (const word of text.split(" ")) {
    if ((line + " " + word).trim().length > width) {
      lines.push(line);
      line = word;
    } else {
      line = (line + " " + word).trim();
    }
  }
  if (line) lines.push(line);
  return lines;
}

// History (route_observations), the historical-average baseline, Model A's live forecast at
// its 20/60/120/180/240-min horizons, and the selected time's event-adjusted prediction
// (from /predict, shared with RoutePrediction via DashboardPage) on one time axis.
export default function RouteDetailChart({ routeName, prediction }) {
  const [hours, setHours] = useState(72);
  const [history, setHistory] = useState(null);
  const [error, setError] = useState(null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    const id = setInterval(() => setTick((t) => t + 1), REFRESH_MS);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    if (!routeName) return;
    let cancelled = false;
    setError(null);
    getRouteHistory(routeName, hours)
      .then((res) => !cancelled && setHistory(res))
      .catch((err) => !cancelled && setError(err.message));
    // guards against a stale, slower request overwriting a newer one when the user
    // switches routes/windows quickly — also covers StrictMode's dev double-invoke
    return () => {
      cancelled = true;
    };
  }, [routeName, hours, tick]);

  useEffect(() => setHistory(null), [routeName, hours]);

  if (!routeName) {
    return <div className="panel">Select a route to see its history.</div>;
  }
  if (error) {
    return <div className="panel">History unavailable: {error}</div>;
  }
  if (!history) {
    return <div className="panel">Loading history…</div>;
  }

  const observed = history.points.map((p) => ({ x: Date.parse(p.collected_at), y: p.duration_minutes }));
  const average = history.historical_average.map((p) => ({ x: Date.parse(p.at), y: p.duration_minutes }));
  const now = Date.now();
  const xMin = now - hours * 3600 * 1000;
  const xMax = now + LOOKAHEAD_MS;

  // this route's prediction only (DashboardPage may still hold the previous route's)
  const pred = prediction && prediction.route_name === routeName ? prediction : null;
  const horizons = pred?.model_a_horizons ?? [];
  const lastObserved = observed[observed.length - 1];
  const forecast = horizons.map((h) => ({ x: Date.parse(h.target_time), y: h.predicted_duration_minutes, minutes: h.minutes_ahead }));
  // join the forecast to the newest reading so it reads as a continuation of the line
  const forecastLine = lastObserved && forecast.length ? [{ ...lastObserved, joint: true }, ...forecast] : forecast;

  const selectedMs = pred ? Date.parse(pred.target_datetime) : null;
  const selectedY = pred ? pred.adjusted_duration_minutes ?? pred.predicted_duration_minutes : null;
  const selectedOnChart = selectedMs !== null && selectedY !== null && selectedMs >= xMin && selectedMs <= xMax;

  const accent = cssVar("--color-accent");
  const historical = cssVar("--color-chart-historical");
  const forecastColor = cssVar("--color-chart-predicted-marker");
  const selectedColor = cssVar("--color-warning");

  const datasets = [
    {
      label: "Observed",
      data: observed,
      borderColor: accent,
      backgroundColor: accent,
      tension: 0.2,
      pointRadius: 1.5,
      borderWidth: 2,
    },
    {
      label: "Typical (historical average)",
      data: average,
      borderColor: historical,
      backgroundColor: historical,
      borderDash: [6, 4],
      pointRadius: 0,
      borderWidth: 1.5,
      tension: 0.3,
    },
  ];
  if (forecastLine.length) {
    datasets.push({
      label: "Model A forecast",
      data: forecastLine,
      borderColor: forecastColor,
      backgroundColor: forecastColor,
      borderDash: [3, 3],
      borderWidth: 2,
      pointRadius: forecastLine.map((p) => (p.joint ? 0 : 4)),
      pointHoverRadius: forecastLine.map((p) => (p.joint ? 0 : 6)),
    });
  }
  if (selectedOnChart) {
    datasets.push({
      label: "Your selected time",
      data: [{ x: selectedMs, y: selectedY }],
      borderColor: selectedColor,
      backgroundColor: selectedColor,
      pointStyle: "rectRot",
      pointRadius: 8,
      pointHoverRadius: 10,
      showLine: false,
    });
  }

  const textColor = cssVar("--color-text-secondary");
  const gridColor = cssVar("--color-chart-grid");
  const axis = { ticks: { color: textColor }, grid: { color: gridColor }, border: { color: gridColor } };
  const options = {
    responsive: true,
    interaction: { mode: "nearest", intersect: false },
    plugins: {
      legend: { display: true, labels: { color: textColor, usePointStyle: true, boxHeight: 6 } },
      tooltip: {
        filter: (item) => !item.raw.joint,
        callbacks: {
          title: (items) => (items.length ? formatTime(items[0].parsed.x) : ""),
          label: (item) => {
            const y = item.parsed.y;
            if (item.dataset.label === "Model A forecast") return `Model A, +${item.raw.minutes} min: ${y} min`;
            if (item.dataset.label === "Your selected time") {
              const adj = pred.adjustment_pct ? ` (${MODEL_LABELS[pred.forecast_model]} ${pred.predicted_duration_minutes} min, +${pred.adjustment_pct}% events)` : "";
              return `Your selected time: ${y} min${adj}`;
            }
            return `${item.dataset.label}: ${y} min`;
          },
          afterBody: (items) =>
            items.some((i) => i.dataset.label === "Your selected time") && pred?.explanation ? wrap(pred.explanation) : [],
        },
      },
    },
    scales: {
      x: {
        ...axis,
        type: "linear",
        min: xMin,
        max: xMax,
        afterBuildTicks: (scale) => {
          scale.ticks = hourTicks(xMin, xMax, TICK_HOURS[hours] ?? 12);
        },
        ticks: { ...axis.ticks, autoSkip: false, maxRotation: 0, callback: (v) => tickLabel(v) },
      },
      y: { ...axis, title: { display: true, text: "travel time (min)", color: textColor } },
    },
  };

  return (
    <div className="panel">
      <div className="panel__header">
        <h2>{routeName}</h2>
        <div className="window-select">
          {WINDOWS.map((w) => (
            <button
              key={w.hours}
              className={hours === w.hours ? "window-btn window-btn--active" : "window-btn"}
              onClick={() => setHours(w.hours)}
            >
              {w.label}
            </button>
          ))}
        </div>
      </div>
      {history.points.length === 0 ? (
        <p>No successful observations in this window yet.</p>
      ) : (
        <Line data={{ datasets }} options={options} />
      )}
      {pred && (
        <p className="route-chart__caption">
          <strong>
            {pred.target_datetime.slice(0, 10)} {String(pred.hour).padStart(2, "0")}:00 —{" "}
            {selectedY} min
          </strong>{" "}
          ({MODEL_LABELS[pred.forecast_model] ?? pred.forecast_model}
          {pred.adjustment_pct ? `, +${pred.adjustment_pct}% for events` : ""}
          {selectedOnChart ? ", ◆ on the chart" : ", outside the chart's range"}). {pred.explanation}
          {horizons.length === 0 && pred.model_a_unavailable_reason && (
            <>
              {" "}
              No Model A forecast line
              {pred.explanation.includes(pred.model_a_unavailable_reason) ? " (see above)." : `: ${pred.model_a_unavailable_reason}`}
            </>
          )}
        </p>
      )}
    </div>
  );
}
