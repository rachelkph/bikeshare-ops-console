import { useCallback, useEffect, useState } from "react";
import AdminLogin from "./admin/AdminLogin";
import { useAdmin } from "./auth";
import OperatorView from "./operator/OperatorView";
import PlannerView from "./planner/PlannerView";
import { type Theme, toggleTheme, useTheme } from "./theme";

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

/** A ring with a hub: an abstract wheel/dock, drawn rather than borrowed. */
function BrandMark() {
  return (
    <svg className="brand-mark" viewBox="0 0 20 20" aria-hidden="true">
      <circle cx="10" cy="10" r="7" fill="none" stroke="currentColor" strokeWidth="3" />
      <circle cx="10" cy="10" r="2" fill="currentColor" />
    </svg>
  );
}

function ThemeIcon({ theme }: { theme: Theme }) {
  // Shows the theme a click switches to: a moon in light mode, a sun in dark.
  return theme === "light" ? (
    <svg viewBox="0 0 20 20" aria-hidden="true">
      <path d="M16.5 12.4A7 7 0 0 1 7.6 3.5a7 7 0 1 0 8.9 8.9Z" fill="currentColor" />
    </svg>
  ) : (
    <svg viewBox="0 0 20 20" aria-hidden="true">
      <circle cx="10" cy="10" r="3.6" fill="currentColor" />
      <path
        d="M10 1.8v2.1M10 16.1v2.1M1.8 10h2.1M16.1 10h2.1M4.2 4.2l1.5 1.5M14.3 14.3l1.5 1.5M4.2 15.8l1.5-1.5M14.3 5.7l1.5-1.5"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
      />
    </svg>
  );
}

export default function App() {
  const route = useHashRoute();
  const theme = useTheme();
  const { token, signIn, signOut } = useAdmin();
  const [loginOpen, setLoginOpen] = useState(false);
  const onAdminClick = useCallback(() => setLoginOpen(true), []);
  const closeLogin = useCallback(() => setLoginOpen(false), []);

  // React owns the attribute, so the CSS theme and anything reading
  // useTheme() (the map, the toggle) can't drift apart.
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);

  return (
    <>
      <header className="app-header">
        <h1 className="app-title">
          <BrandMark />
          <span className="app-title-text">Bikeshare Ops</span>
        </h1>
        <nav className="tab-bar" aria-label="Views">
          {TABS.map((tab) => (
            <a
              key={tab.route}
              href={tab.href}
              aria-current={route === tab.route ? "page" : undefined}
            >
              {tab.label}
            </a>
          ))}
        </nav>
        {token !== null ? (
          <div className="admin-chip">
            <span>Signed in as admin</span>
            <button type="button" className="admin-signout" onClick={signOut}>
              Sign out
            </button>
          </div>
        ) : null}
        <button
          type="button"
          className="icon-button theme-toggle"
          onClick={toggleTheme}
          aria-label={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"}
        >
          <ThemeIcon theme={theme} />
        </button>
      </header>
      <main className={`app-main app-main--${route}`}>
        {route === "operator" ? (
          <OperatorView />
        ) : route === "planner" ? (
          <PlannerView />
        ) : (
          <section className="page">
            <div className="panel page-card">
              <h2 className="page-title">Rider</h2>
              <p className="muted">{PLACEHOLDER}</p>
            </div>
          </section>
        )}
      </main>
      <footer className="app-footer">
        <span>
          Uses publicly available bikeshare data; not affiliated with or endorsed by Citi Bike or
          Lyft.
        </span>
        <button type="button" className="footer-link" onClick={onAdminClick}>
          Admin
        </button>
      </footer>
      {loginOpen ? <AdminLogin onClose={closeLogin} onSignIn={signIn} /> : null}
    </>
  );
}
