import { useEffect, useMemo, useState } from "react";
import { CircleMarker, MapContainer, Polyline, TileLayer, Tooltip, useMap } from "react-leaflet";
import "leaflet/dist/leaflet.css";
import { cssVar } from "../theme/cssVar.js";

// Route polylines are precomputed by scraping/geocode_routes.py (OSRM over OpenStreetMap)
// and served as a static file — the public OSRM demo server is never called at runtime.
const GEOMETRY_URL = "/route_geometry.json";
let geometryPromise = null; // fetched once per page load, shared by every render
function loadGeometry() {
  geometryPromise ??= fetch(GEOMETRY_URL).then((res) => {
    if (!res.ok) throw new Error(`${GEOMETRY_URL} -> ${res.status}`);
    return res.json();
  });
  return geometryPromise;
}

// Standard OpenStreetMap tiles — free, no API key, attribution required (OSMF tile usage
// policy: fine for light, interactive use like this). CARTO's Voyager/Positron were the
// first choice but now serve an "API key required" placeholder (checked 2026-10-25).
const TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const TILE_ATTRIBUTION =
  '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors · routing: OSRM';
const BENGALURU_CENTER = [12.9716, 77.5946];

const LEVEL_LABELS = {
  low: "Low congestion",
  moderate: "Moderate congestion",
  high: "High congestion",
  unknown: "No prediction",
};

function FitToRoute({ coords }) {
  const map = useMap();
  useEffect(() => {
    if (coords?.length) map.fitBounds(coords, { padding: [28, 28] });
  }, [map, coords]);
  return null;
}

export default function RouteNavigation({ routeName, prediction, date, hour }) {
  const [geometry, setGeometry] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    loadGeometry()
      .then((g) => !cancelled && setGeometry(g))
      .catch((err) => !cancelled && setError(err.message));
    return () => {
      cancelled = true;
    };
  }, []);

  const route = geometry?.routes?.[routeName];
  const level = prediction?.congestion_level ?? "unknown";
  // read once per level change, so the line follows tokens.css like the chart does
  const colors = useMemo(
    () => ({ line: cssVar(`--color-congestion-${level}`), casing: cssVar("--color-route-casing") }),
    [level]
  );

  if (!routeName) return null;

  return (
    <div className="panel route-navigation">
      <div className="panel__header">
        <h2>Route map</h2>
        <span className={`badge route-navigation__badge route-navigation__badge--${level}`}>{LEVEL_LABELS[level]}</span>
      </div>

      {error && <p className="route-navigation__error">Route map unavailable: {error}</p>}
      {!error && geometry && !route && (
        <p className="route-navigation__error">
          No map geometry for this route yet — run <code>python scraping/geocode_routes.py</code>.
        </p>
      )}

      <div className="route-navigation__map">
        <MapContainer center={BENGALURU_CENTER} zoom={12} scrollWheelZoom={false} style={{ height: "100%" }}>
          <TileLayer url={TILE_URL} attribution={TILE_ATTRIBUTION} maxZoom={19} />
          {route && (
            <>
              <FitToRoute coords={route.coords} />
              <Polyline positions={route.coords} pathOptions={{ color: colors.casing, weight: 9, opacity: 0.9 }} />
              <Polyline positions={route.coords} pathOptions={{ color: colors.line, weight: 5, opacity: 1 }} />
              <CircleMarker
                center={route.coords[0]}
                radius={6}
                pathOptions={{ color: colors.casing, fillColor: colors.line, fillOpacity: 1, weight: 2 }}
              >
                <Tooltip>Start</Tooltip>
              </CircleMarker>
              <CircleMarker
                center={route.coords[route.coords.length - 1]}
                radius={6}
                pathOptions={{ color: colors.line, fillColor: colors.casing, fillOpacity: 1, weight: 3 }}
              >
                <Tooltip>Destination</Tooltip>
              </CircleMarker>
            </>
          )}
        </MapContainer>
      </div>

      <p className="route-navigation__meta">
        {prediction?.congestion_ratio != null ? (
          <>
            TrafficIQ predicts {prediction.adjusted_duration_minutes ?? prediction.predicted_duration_minutes} min for{" "}
            {date} {String(hour).padStart(2, "0")}:00 — {prediction.congestion_ratio}× this route's free-flow time (
            {prediction.free_flow_minutes} min).
          </>
        ) : (
          <>Line colour follows TrafficIQ's prediction once it loads.</>
        )}{" "}
        {route && (
          <>
            Drawn line {route.distance_km} km
            {route.google_distance_km ? ` (Google-timed route: ${route.google_distance_km} km)` : ""}.
          </>
        )}
      </p>
      <ul className="route-navigation__legend">
        <li><span className="route-navigation__swatch route-navigation__swatch--low" />under 1.3× free-flow</li>
        <li><span className="route-navigation__swatch route-navigation__swatch--moderate" />1.3–1.8×</li>
        <li><span className="route-navigation__swatch route-navigation__swatch--high" />over 1.8×</li>
        <li>(amber/red also need ≥ 1.5 / 3 extra min, so very short routes don't change colour on rounding alone)</li>
      </ul>
    </div>
  );
}
