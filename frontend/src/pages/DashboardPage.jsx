import { useState } from "react";
import AppHeader from "../components/AppHeader.jsx";
import RouteList from "../components/RouteList.jsx";
import RouteDetailChart from "../components/RouteDetailChart.jsx";
import RoutePrediction from "../components/RoutePrediction.jsx";
import NearbyEvents from "../components/NearbyEvents.jsx";

export default function DashboardPage() {
  const [selectedRoute, setSelectedRoute] = useState(null);

  return (
    <div className="dashboard">
      <AppHeader />
      <div className="dashboard__body">
        <div className="dashboard__left">
          <RouteList selectedRoute={selectedRoute} onSelectRoute={setSelectedRoute} />
          <RouteDetailChart routeName={selectedRoute} />
          <RoutePrediction routeName={selectedRoute} />
          <NearbyEvents routeName={selectedRoute} />
        </div>
      </div>
    </div>
  );
}
