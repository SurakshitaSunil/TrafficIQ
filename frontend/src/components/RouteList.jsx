import { useEffect, useState } from "react";
import { getRoutes } from "../api/client.js";

function statusClass(status, speed) {
  if (status !== "ok") return "route-select__current--error";
  if (speed != null && speed < 10) return "route-select__current--suspect";
  return "route-select__current--ok";
}

export default function RouteList({ selectedRoute, onSelectRoute }) {
  const [routes, setRoutes] = useState([]);
  const [error, setError] = useState(null);

  useEffect(() => {
    getRoutes().then(setRoutes).catch((err) => setError(err.message));
  }, []);

  if (error) return <div className="panel">Routes unavailable: {error}</div>;

  const current = routes.find((r) => r.name === selectedRoute);

  return (
    <div className="panel route-select">
      <label className="field">
        Select the route
        <select value={selectedRoute ?? ""} onChange={(e) => onSelectRoute(e.target.value || null)}>
          <option value="" disabled>
            Choose a route…
          </option>
          {routes.map((r) => (
            <option key={r.name} value={r.name}>
              {r.name}
            </option>
          ))}
        </select>
      </label>
      {current && (
        <p className={`route-select__current ${statusClass(current.status, current.implied_speed_kmh)}`}>
          Now: {current.duration_text ?? "—"} · {current.distance_text ?? "—"} ·{" "}
          <span className="route-select__speed">
            {current.implied_speed_kmh != null ? `${current.implied_speed_kmh} km/h` : "—"}
          </span>
          {current.status !== "ok" && (
            <span className="route-select__status"> · {current.status ?? "no data"}</span>
          )}
        </p>
      )}
    </div>
  );
}
