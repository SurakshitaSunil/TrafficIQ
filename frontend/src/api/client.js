const API_BASE = "http://localhost:8000";

async function getJson(path) {
  const res = await fetch(`${API_BASE}${path}`);
  if (!res.ok) {
    throw new Error(`${path} -> ${res.status}`);
  }
  return res.json();
}

export function getStatus() {
  return getJson("/api/status");
}

export function getRoutes() {
  return getJson("/api/routes");
}

export function getRouteHistory(routeName, hours = 72) {
  return getJson(`/api/routes/${encodeURIComponent(routeName)}/history?hours=${hours}`);
}

export function getEvents(limit = 20, offset = 0) {
  return getJson(`/api/events?limit=${limit}&offset=${offset}`);
}

export function getRoutePrediction(routeName, date, hour) {
  const params = new URLSearchParams({ date });
  if (hour !== null && hour !== undefined) params.set("hour", hour);
  return getJson(`/api/routes/${encodeURIComponent(routeName)}/predict?${params}`);
}

export function getNearbyEvents(routeName, days = 7, limit = 20, offset = 0) {
  return getJson(
    `/api/routes/${encodeURIComponent(routeName)}/nearby-events?days=${days}&limit=${limit}&offset=${offset}`
  );
}
