import { useEffect, useState } from "react";
import { getEvents } from "../api/client.js";
import { shortSource } from "../lib/format.js";

const PAGE_SIZE = 20;

export default function EventsFeed() {
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState(null);

  // Initial load. Guarded against StrictMode's dev-only double-invoke (and any real
  // unmount race) with a cancelled flag — without it, two concurrent offset=0 fetches
  // both resolve and get appended, producing duplicate items/keys.
  useEffect(() => {
    let cancelled = false;
    getEvents(PAGE_SIZE, 0)
      .then((res) => {
        if (cancelled) return;
        setItems(res.items);
        setTotal(res.total);
      })
      .catch((err) => !cancelled && setError(err.message));
    return () => {
      cancelled = true;
    };
  }, []);

  const loadMore = () => {
    getEvents(PAGE_SIZE, items.length)
      .then((res) => {
        setItems((prev) => [...prev, ...res.items]);
        setTotal(res.total);
      })
      .catch((err) => setError(err.message));
  };

  if (error) return <div className="panel">Events unavailable: {error}</div>;

  return (
    <div className="panel events-feed">
      <h2>Recent news &amp; social ({total})</h2>
      <ul>
        {items.map((e) => (
          <li key={e.id}>
            <a href={e.url} target="_blank" rel="noreferrer">
              {e.title}
            </a>
            <div className="events-feed__meta">
              {shortSource(e.source_name)} · {(e.published_at ?? e.collected_at).slice(0, 16).replace("T", " ")}
            </div>
          </li>
        ))}
      </ul>
      {items.length < total && (
        <button className="window-btn" onClick={loadMore}>
          Load more
        </button>
      )}
    </div>
  );
}
