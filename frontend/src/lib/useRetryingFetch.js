import { useEffect, useState } from "react";

const RETRY_MS = 10_000;

// Loads once, and while that keeps failing (backend down when the page opened) retries every
// RETRY_MS until it succeeds — so a panel recovers by itself instead of needing a page reload.
export default function useRetryingFetch(load) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    let timer = null;
    const attempt = () =>
      load()
        .then((res) => {
          if (cancelled) return;
          setData(res);
          setError(null);
        })
        .catch((err) => {
          if (cancelled) return;
          setError(err.message);
          timer = setTimeout(attempt, RETRY_MS);
        });
    attempt();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [load]);

  return { data, error };
}
