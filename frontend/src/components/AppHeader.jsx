import { useEffect, useState } from "react";
import logo from "../assets/trafficiq_logo.png";
import { getStatus } from "../api/client";

const STATUS_REFRESH_MS = 60_000;

function ago(iso) {
  if (!iso) return "never";
  const minutes = Math.round((Date.now() - new Date(iso).getTime()) / 60_000);
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 48 * 60) return `${Math.round(minutes / 60)} h ago`;
  return `${Math.round(minutes / 1440)} days ago`;
}

// Live collection status (FR3): route readings and X separately, because X is the one
// source that can break silently (locked/logged-out account) — see scraping/x_status.py.
function CollectionStatus() {
  const [status, setStatus] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const load = () =>
      getStatus()
        .then((s) => !cancelled && (setStatus(s), setFailed(false)))
        .catch(() => !cancelled && setFailed(true));
    load();
    const id = setInterval(load, STATUS_REFRESH_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, []);

  if (failed) return <span className="collection-status collection-status--bad">Backend unreachable</span>;
  if (!status) return null;

  return (
    <span className="collection-status">
      <span className={status.is_collecting ? "" : "collection-status--bad"}>
        Routes: {status.is_collecting ? "live" : "stale"}, updated {ago(status.observations_latest)}
      </span>
      <span
        className={status.x_is_healthy ? "" : "collection-status--bad"}
        title={status.x_last_error ?? ""}
      >
        X: last fetch {ago(status.x_last_success)}
        {status.x_consecutive_failures > 0 && ` · ${status.x_consecutive_failures} failed in a row — refresh session`}
      </span>
    </span>
  );
}

export default function AppHeader() {
  return (
    <header className="app-header">
      <img className="app-header__logo" src={logo} alt="" />
      <h1>TrafficIQ</h1>
      <CollectionStatus />
    </header>
  );
}
