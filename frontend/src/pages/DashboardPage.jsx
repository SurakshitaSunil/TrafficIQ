import { useEffect, useState } from "react";
import { getRoutePrediction } from "../api/client.js";
import AppHeader from "../components/AppHeader.jsx";
import RouteList from "../components/RouteList.jsx";
import RouteDetailChart from "../components/RouteDetailChart.jsx";
import RoutePrediction from "../components/RoutePrediction.jsx";
import RouteNavigation from "../components/RouteNavigation.jsx";
import NearbyEvents from "../components/NearbyEvents.jsx";

const PREDICTION_REFRESH_MS = 5 * 60 * 1000; // Model A's forecast moves with each ~20-min reading

// local calendar date — toISOString() is UTC, which in IST is still "yesterday" until 05:30
function todayIso() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

export default function DashboardPage() {
  const [selectedRoute, setSelectedRoute] = useState(null);
  // shared by RoutePrediction (numbers) and RouteNavigation (map colour), fetched once
  const [date, setDate] = useState(todayIso());
  const [hour, setHour] = useState(new Date().getHours());
  const [prediction, setPrediction] = useState(null);
  const [predictionError, setPredictionError] = useState(null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    const id = setInterval(() => setTick((t) => t + 1), PREDICTION_REFRESH_MS);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    if (!selectedRoute) return;
    let cancelled = false;
    setPredictionError(null);
    getRoutePrediction(selectedRoute, date, hour)
      .then((res) => !cancelled && setPrediction(res))
      .catch((err) => !cancelled && setPredictionError(err.message));
    return () => {
      cancelled = true;
    };
  }, [selectedRoute, date, hour, tick]);

  // a new route/date/hour clears the old numbers; the periodic refresh (tick) doesn't, so no flicker
  useEffect(() => setPrediction(null), [selectedRoute, date, hour]);

  return (
    <div className="dashboard">
      <AppHeader />
      <div className="dashboard__body">
        <div className="dashboard__left">
          <RouteList selectedRoute={selectedRoute} onSelectRoute={setSelectedRoute} />
          <RouteDetailChart routeName={selectedRoute} prediction={prediction} />
          <RoutePrediction
            routeName={selectedRoute}
            date={date}
            hour={hour}
            onDateChange={setDate}
            onHourChange={setHour}
            prediction={prediction}
            error={predictionError}
          />
          <NearbyEvents routeName={selectedRoute} />
        </div>
        <div className="dashboard__right">
          <RouteNavigation routeName={selectedRoute} prediction={prediction} date={date} hour={hour} />
        </div>
      </div>
    </div>
  );
}
