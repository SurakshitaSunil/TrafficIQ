import { useEffect, useState } from "react";
import { getRoutePrediction } from "../api/client.js";
import AppHeader from "../components/AppHeader.jsx";
import RouteList from "../components/RouteList.jsx";
import RouteDetailChart from "../components/RouteDetailChart.jsx";
import RoutePrediction from "../components/RoutePrediction.jsx";
import RouteNavigation from "../components/RouteNavigation.jsx";
import NearbyEvents from "../components/NearbyEvents.jsx";

function todayIso() {
  return new Date().toISOString().slice(0, 10);
}

export default function DashboardPage() {
  const [selectedRoute, setSelectedRoute] = useState(null);
  // shared by RoutePrediction (numbers) and RouteNavigation (map colour), fetched once
  const [date, setDate] = useState(todayIso());
  const [hour, setHour] = useState(new Date().getHours());
  const [prediction, setPrediction] = useState(null);
  const [predictionError, setPredictionError] = useState(null);

  useEffect(() => {
    if (!selectedRoute) return;
    let cancelled = false;
    setPrediction(null);
    setPredictionError(null);
    getRoutePrediction(selectedRoute, date, hour)
      .then((res) => !cancelled && setPrediction(res))
      .catch((err) => !cancelled && setPredictionError(err.message));
    return () => {
      cancelled = true;
    };
  }, [selectedRoute, date, hour]);

  return (
    <div className="dashboard">
      <AppHeader />
      <div className="dashboard__body">
        <div className="dashboard__left">
          <RouteList selectedRoute={selectedRoute} onSelectRoute={setSelectedRoute} />
          <RouteDetailChart routeName={selectedRoute} />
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
