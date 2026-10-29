import { useEffect, useState } from "react";
import { getRoutePrediction, getStatus } from "../api/client.js";
import useRetryingFetch from "../lib/useRetryingFetch.js";
import AppHeader from "../components/AppHeader.jsx";
import RouteList from "../components/RouteList.jsx";
import RouteDetailChart from "../components/RouteDetailChart.jsx";
import RoutePrediction from "../components/RoutePrediction.jsx";
import RouteNavigation from "../components/RouteNavigation.jsx";
import NearbyEvents from "../components/NearbyEvents.jsx";

const PREDICTION_REFRESH_MS = 5 * 60 * 1000; // Model A's forecast moves with each ~20-min reading

// Furthest ahead a prediction is offered. Beyond Model A's 4 h window it's the typical traffic
// for that weekday/hour, learned from the collected weeks — fine for the coming month, but
// not a forecast for a different season, and the event sources only announce days ahead.
const MAX_DAYS_AHEAD = 30;

// local calendar date — toISOString() is UTC, which in IST is still "yesterday" until 05:30
function localIso(d) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function todayIso() {
  return localIso(new Date());
}

// Dates the app can predict for: from the first collected reading (before it there is no data
// for the route at all) to MAX_DAYS_AHEAD from today. min is null until /api/status answers.
function dateRange(status) {
  const max = new Date();
  max.setDate(max.getDate() + MAX_DAYS_AHEAD);
  return {
    min: status?.observations_earliest ? localIso(new Date(status.observations_earliest)) : null,
    max: localIso(max),
    daysAhead: MAX_DAYS_AHEAD,
  };
}

// why a date can't be predicted for, or null if it can (ISO dates compare correctly as strings)
function dateProblem(date, range) {
  if (!date) return { kind: "empty" };
  if (range.min && date < range.min) return { kind: "past" };
  if (date > range.max) return { kind: "future" };
  return null;
}

export default function DashboardPage() {
  const [selectedRoute, setSelectedRoute] = useState(null);
  // shared by RoutePrediction (numbers) and RouteNavigation (map colour), fetched once
  const [date, setDate] = useState(todayIso());
  const [hour, setHour] = useState(new Date().getHours());
  const [prediction, setPrediction] = useState(null);
  const [predictionError, setPredictionError] = useState(null);
  const [tick, setTick] = useState(0);
  const { data: status } = useRetryingFetch(getStatus);
  const range = dateRange(status);
  const problem = dateProblem(date, range);
  const blocked = problem !== null;

  useEffect(() => {
    const id = setInterval(() => setTick((t) => t + 1), PREDICTION_REFRESH_MS);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    if (!selectedRoute || blocked) return;
    let cancelled = false;
    setPredictionError(null);
    getRoutePrediction(selectedRoute, date, hour)
      .then((res) => !cancelled && setPrediction(res))
      .catch((err) => !cancelled && setPredictionError(err.message));
    return () => {
      cancelled = true;
    };
  }, [selectedRoute, date, hour, tick, blocked]);

  // a new route/date/hour clears the old numbers; the periodic refresh (tick) doesn't, so no flicker
  useEffect(() => setPrediction(null), [selectedRoute, date, hour]);

  return (
    <div className="dashboard">
      <AppHeader />
      <div className="dashboard__body">
        <div className="dashboard__left">
          <RouteList selectedRoute={selectedRoute} onSelectRoute={setSelectedRoute} />
          <RouteDetailChart routeName={selectedRoute} prediction={blocked ? null : prediction} />
          <RoutePrediction
            routeName={selectedRoute}
            date={date}
            hour={hour}
            onDateChange={setDate}
            onHourChange={setHour}
            prediction={blocked ? null : prediction}
            error={blocked ? null : predictionError}
            dateRange={range}
            dateProblem={problem}
          />
          <NearbyEvents routeName={selectedRoute} />
        </div>
        <div className="dashboard__right">
          <RouteNavigation routeName={selectedRoute} prediction={blocked ? null : prediction} date={date} hour={hour} />
        </div>
      </div>
    </div>
  );
}
