import logo from "../assets/trafficiq_logo.png";

export default function AppHeader() {
  return (
    <header className="app-header">
      <img className="app-header__logo" src={logo} alt="" />
      <h1>TrafficIQ</h1>
    </header>
  );
}
