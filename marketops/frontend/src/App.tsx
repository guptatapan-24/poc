import { Route, Routes } from "react-router-dom";
import { Layout } from "./components/Layout";
import Agents from "./pages/Agents";
import Approvals from "./pages/Approvals";
import Compliance from "./pages/Compliance";
import Events from "./pages/Events";
import Execution from "./pages/Execution";
import IncidentDetailPage from "./pages/IncidentDetail";
import Incidents from "./pages/Incidents";
import Market from "./pages/Market";
import OverviewPage from "./pages/Overview";
import Rebalancer from "./pages/Rebalancer";
import Reliability from "./pages/Reliability";
import Risk from "./pages/Risk";

export default function App() {
  return (
    <Layout>
      <Routes>
        <Route path="/" element={<OverviewPage />} />
        <Route path="/market" element={<Market />} />
        <Route path="/risk" element={<Risk />} />
        <Route path="/execution" element={<Execution />} />
        <Route path="/agents" element={<Agents />} />
        <Route path="/events" element={<Events />} />
        <Route path="/incidents" element={<Incidents />} />
        <Route path="/incidents/:id" element={<IncidentDetailPage />} />
        <Route path="/approvals" element={<Approvals />} />
        <Route path="/reliability" element={<Reliability />} />
        <Route path="/compliance" element={<Compliance />} />
        <Route path="/rebalancer" element={<Rebalancer />} />
      </Routes>
    </Layout>
  );
}
