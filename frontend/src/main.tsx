import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./styles.css";
import "./tailwind.css";
import "./components/ui/ui.css";

if (new URLSearchParams(window.location.search).get("overlay") === "1")
  document.documentElement.dataset.overlay = "1";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
