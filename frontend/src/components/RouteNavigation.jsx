import { useEffect, useMemo, useRef, useState } from "react";
import { CircleMarker, MapContainer, Polyline, TileLayer, Tooltip, useMap } from "react-leaflet";
import L from "leaflet";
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

const EXPAND_ICON =
  '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="currentColor" d="M3 3h7v2H5v5H3zm11 0h7v7h-2V5h-5zM3 14h2v5h5v2H3zm16 0h2v7h-7v-2h5z"/></svg>';
const COLLAPSE_ICON =
  '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="currentColor" d="M8 3h2v7H3V8h5zm6 0h2v5h5v2h-7zM3 14h7v7H8v-5H3zm11 0h7v2h-5v5h-2z"/></svg>';

// Fullscreen toggle as a standard Leaflet control (same approach as the leaflet.fullscreen
// plugin): the browser Fullscreen API on the map container, so Escape exits it natively.
function FullscreenControl({ coords }) {
  const map = useMap();
  const coordsRef = useRef(coords);
  coordsRef.current = coords;
  useEffect(() => {
    const container = map.getContainer();
    if (!container.requestFullscreen) return; // browser without the Fullscreen API: no button
    let button;
    const control = L.control({ position: "topright" });
    control.onAdd = () => {
      const bar = L.DomUtil.create("div", "leaflet-bar leaflet-control");
      button = L.DomUtil.create("a", "route-navigation__fullscreen", bar);
      button.href = "#";
      button.setAttribute("role", "button");
      L.DomEvent.disableClickPropagation(bar);
      L.DomEvent.on(button, "click", (e) => {
        L.DomEvent.preventDefault(e);
        if (document.fullscreenElement === container) document.exitFullscreen();
        else container.requestFullscreen();
      });
      return bar;
    };
    const sync = () => {
      const on = document.fullscreenElement === container;
      button.innerHTML = on ? COLLAPSE_ICON : EXPAND_ICON;
      button.title = on ? "Exit full screen (Esc)" : "View full screen";
      button.setAttribute("aria-label", button.title);
      // the container changed size: once the browser has laid it out, re-measure and re-fit the route
      requestAnimationFrame(() => {
        map.invalidateSize();
        if (coordsRef.current?.length) map.fitBounds(coordsRef.current, { padding: [28, 28] });
      });
    };
    // the browser exits on Escape itself; this covers cases where the key reaches the page instead
    const onKey = (e) => e.key === "Escape" && document.fullscreenElement === container && document.exitFullscreen();
    control.addTo(map);
    sync();
    document.addEventListener("fullscreenchange", sync);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("fullscreenchange", sync);
      document.removeEventListener("keydown", onKey);
      control.remove();
    };
  }, [map]);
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
          <FullscreenControl coords={route?.coords} />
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
