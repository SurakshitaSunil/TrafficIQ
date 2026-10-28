import { useEffect, useState } from "react";
import { getNearbyEvents } from "../api/client.js";
import { shortSource } from "../lib/format.js";

const PAGE_SIZE = 20;
const DAYS = 7;

export default function NearbyEvents({ routeName }) {
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [scope, setScope] = useState(null); // {scope, scope_label, days} from the backend
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!routeName) return;
    let cancelled = false;
    setItems([]);
    setTotal(0);
    setScope(null);
    setError(null);
    getNearbyEvents(routeName, DAYS, PAGE_SIZE, 0)
      .then((res) => {
        if (cancelled) return;
        setItems(res.items);
        setTotal(res.total);
        setScope({ scope: res.scope, label: res.scope_label, days: res.days });
      })
      .catch((err) => !cancelled && setError(err.message));
    return () => {
      cancelled = true;
    };
  }, [routeName]);

  const loadMore = () => {
    getNearbyEvents(routeName, DAYS, PAGE_SIZE, items.length)
      .then((res) => {
        setItems((prev) => [...prev, ...res.items]);
        setTotal(res.total);
      })
      .catch((err) => setError(err.message));
  };

  if (!routeName) return null;
  if (error) return <div className="panel">Nearby events unavailable: {error}</div>;

  return (
    <div className="panel events-feed nearby-events">
      {/* "Near your route" = a venue/place on this route; otherwise the backend falls back
          to city-wide happenings, labelled as such (nearby_events_service.py) */}
      <h2>
        {scope?.label ?? "Nearby events"} ({total})
      </h2>
      {scope?.scope === "city" && <p className="events-feed__meta">Nothing found near this route — showing events elsewhere in the city.</p>}
      {items.length === 0 ? (
        <p>{scope ? `No events found in the last ${scope.days} days.` : "Loading…"}</p>
      ) : (
        <ul>
          {items.map((e) => (
            <li key={e.id}>
              <span className="nearby-events__icon" aria-hidden="true">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M12 21s-7-6.2-7-11.5a7 7 0 0 1 14 0C19 14.8 12 21 12 21z" />
                  <circle cx="12" cy="9.5" r="2.5" />
                </svg>
              </span>
              <div>
                <a href={e.url} target="_blank" rel="noreferrer">
                  {e.title}
                </a>
                {e.traffic_relevant && <span className="badge badge--traffic-relevant">Traffic</span>}
                <div className="events-feed__meta">
                  {shortSource(e.source_name)} · {(e.published_at ?? "").slice(0, 16).replace("T", " ")}
                  {e.matched_place && ` · near ${e.matched_place}`}
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
      {items.length < total && (
        <button className="window-btn" onClick={loadMore}>
          Load more
        </button>
      )}
    </div>
  );
}
