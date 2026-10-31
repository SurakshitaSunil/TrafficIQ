import { getRoutes } from "../api/client.js";
import useRetryingFetch from "../lib/useRetryingFetch.js";

// trailing city/district/state parts of a config address ("Kengeri, Bengaluru" -> "Kengeri");
// display only: the option value stays the route key used for every request
const TRAILING_AREA = /(?:,\s*(?:bengaluru(?: urban| rural)?|bangalore|ramanagara|ramanagaram|karnataka|india))+\s*$/i;

// still collected by the scheduler (Model A uses all 15 routes as neighbour inputs), but not offered
// in the dropdown: too few traffic-event posts ever name them (route audit, 31 Oct 2026)
const HIDDEN_ROUTES = new Set(["palace_grounds_corridor", "kanteerava_stadium_corridor", "iskcon_janmashtami_corridor"]);

function placeName(address) {
  return (address ?? "").replace(TRAILING_AREA, "").trim();
}

function routeLabel(route) {
  const from = placeName(route.origin);
  const to = placeName(route.destination);
  return from && to ? `${from} → ${to}` : route.name;
}

function statusClass(status, speed) {
  if (status !== "ok") return "route-select__current--error";
  if (speed != null && speed < 10) return "route-select__current--suspect";
  return "route-select__current--ok";
}

export default function RouteList({ selectedRoute, onSelectRoute }) {
  const { data, error } = useRetryingFetch(getRoutes);
  const routes = (data ?? []).filter((r) => !HIDDEN_ROUTES.has(r.name));

  if (!data && error) return <div className="panel">Routes unavailable: {error} — retrying automatically…</div>;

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
              {routeLabel(r)}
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
