// The Planner tab: a placeholder until availability forecasting lands.

const HORIZON = ["Now", "15", "30", "45", "60 min"];

export default function PlannerView() {
  return (
    <section className="page">
      <div className="panel page-card">
        <p className="eyebrow">Coming soon</p>
        <h2 className="page-title">Planner</h2>
        <p className="page-lead">Availability forecasts are coming soon.</p>
        <p className="muted">
          This view will predict which stations will run empty or full in the next 15–60 minutes.
        </p>
        <ol className="planner-horizon" aria-hidden="true">
          {HORIZON.map((label) => (
            <li key={label}>{label}</li>
          ))}
        </ol>
      </div>
    </section>
  );
}
