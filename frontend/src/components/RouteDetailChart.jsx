import { useEffect, useState } from "react";
import { Line } from "react-chartjs-2";
import {
  Chart as ChartJS,
  CategoryScale,
  LinearScale,
  PointElement,
  LineElement,
  Tooltip,
  Legend,
} from "chart.js";
import { getRouteHistory } from "../api/client.js";
import { cssVar } from "../theme/cssVar.js";

ChartJS.register(CategoryScale, LinearScale, PointElement, LineElement, Tooltip, Legend);

const WINDOWS = [
  { label: "24h", hours: 24 },
  { label: "72h", hours: 72 },
  { label: "7d", hours: 24 * 7 },
];

function formatLabel(isoString) {
  const d = new Date(isoString);
  return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export default function RouteDetailChart({ routeName }) {
  const [hours, setHours] = useState(72);
  const [history, setHistory] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!routeName) return;
    let cancelled = false;
    setHistory(null);
    setError(null);
    getRouteHistory(routeName, hours)
      .then((res) => !cancelled && setHistory(res))
      .catch((err) => !cancelled && setError(err.message));
    // guards against a stale, slower request overwriting a newer one when the user
    // switches routes/windows quickly — also covers StrictMode's dev double-invoke
    return () => {
      cancelled = true;
    };
  }, [routeName, hours]);

  if (!routeName) {
    return <div className="panel">Select a route to see its history.</div>;
  }
  if (error) {
    return <div className="panel">History unavailable: {error}</div>;
  }
  if (!history) {
    return <div className="panel">Loading history…</div>;
  }

  const data = {
    labels: history.points.map((p) => formatLabel(p.collected_at)),
    datasets: [
      {
        label: `${routeName} — duration (min)`,
        data: history.points.map((p) => p.duration_minutes),
        borderColor: cssVar("--color-accent"),
        backgroundColor: cssVar("--color-accent"),
        tension: 0.2,
        pointRadius: 2,
      },
    ],
  };

  const textColor = cssVar("--color-text-secondary");
  const gridColor = cssVar("--color-chart-grid");
  const axis = { ticks: { color: textColor }, grid: { color: gridColor }, border: { color: gridColor } };
  const options = {
    responsive: true,
    plugins: { legend: { display: false } },
    scales: { x: axis, y: axis },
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
        <Line data={data} options={options} />
      )}
    </div>
  );
}
