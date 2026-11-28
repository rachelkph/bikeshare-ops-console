import { useEffect, useState } from "react";
import OperatorView from "./operator/OperatorView";

type Route = "rider" | "operator" | "planner";

function routeFromHash(hash: string): Route {
  switch (hash) {
    case "#/operator":
      return "operator";
    case "#/planner":
      return "planner";
    default:
      return "rider";
  }
}

function useHashRoute(): Route {
  const [route, setRoute] = useState<Route>(() => routeFromHash(window.location.hash));

  useEffect(() => {
    const onHashChange = () => setRoute(routeFromHash(window.location.hash));
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  return route;
}

const PLACEHOLDER = "In progress — coming in a later phase.";

const TABS: { route: Route; label: string; href: string }[] = [
  { route: "rider", label: "Rider", href: "#/" },
  { route: "operator", label: "Operator", href: "#/operator" },
  { route: "planner", label: "Planner", href: "#/planner" },
];

export default function App() {
  const route = useHashRoute();

  return (
    <>
      <header className="app-header">
        <h1 className="app-title">Bikeshare Ops Console</h1>
        <nav className="tab-bar">
          {TABS.map((tab) => (
            <a key={tab.route} href={tab.href} aria-current={route === tab.route ? "page" : undefined}>
              {tab.label}
            </a>
          ))}
        </nav>
      </header>
      <main className="app-main">
        {route === "operator" ? (
          <OperatorView />
        ) : (
          <p className="placeholder">{PLACEHOLDER}</p>
        )}
      </main>
      <footer className="app-footer">
        Uses publicly available bikeshare data; not affiliated with or endorsed by Citi Bike or
        Lyft.
      </footer>
    </>
  );
}
