import React, { useCallback, useEffect, useRef, useState } from 'react';
import { api, startPolling } from './api/client.js';
import AuditLogTable from './components/AuditLogTable.jsx';
import CorridorMap from './components/CorridorMap.jsx';
import ExplainabilityCard from './components/ExplainabilityCard.jsx';
import GanttTimeline from './components/GanttTimeline.jsx';
import ReviewModal from './components/ReviewModal.jsx';

function originBadgeClass(origin) {
  if (origin === 'VERIFIED_REAL') return 'badge badge-verified';
  if (origin === 'HEURISTIC_FALLBACK') return 'badge badge-heuristic';
  return 'badge badge-synthetic';
}

export default function App() {
  const [lineFilter, setLineFilter] = useState('ALL');
  const [epsKm, setEpsKm] = useState(2.0);
  const [pollingOn, setPollingOn] = useState(true);
  const requestSeqRef = useRef(0);

  const [health, setHealth] = useState(null);
  const [corridor, setCorridor] = useState({
    defects: [],
    train_schedule: [],
    shadow_blocks: [],
    plans: [],
    stations: ['KVZ', 'TTU', 'BTTR', 'SKM', 'NLR'],
    headway_buffer_min: 15,
  });
  const [pendingPlans, setPendingPlans] = useState([]);
  const [auditEntries, setAuditEntries] = useState([]);
  const [lastSolve, setLastSolve] = useState(null);
  const [cascadeResult, setCascadeResult] = useState(null);
  const [strategicResult, setStrategicResult] = useState(null);

  const [selectedPlan, setSelectedPlan] = useState(null);
  const [reviewPlan, setReviewPlan] = useState(null);
  const [busyAction, setBusyAction] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const refreshAll = useCallback(async () => {
    const reqId = ++requestSeqRef.current;
    try {
      const [h, cs, pending, audit] = await Promise.all([
        api.getHealth(),
        api.getCorridorState(lineFilter),
        api.getPendingPlans(lineFilter),
        api.getAuditLog(),
      ]);
      // Drop stale responses if lineFilter changed while this poll was in flight.
      if (reqId !== requestSeqRef.current) return;
      setHealth(h);
      setCorridor(cs);
      setPendingPlans(pending.plans || []);
      setAuditEntries(audit.entries || []);
      setError('');

      setSelectedPlan((prev) => {
        if (!prev) return pending.plans?.[0] || cs.plans?.[0] || null;
        return (
          pending.plans?.find((p) => p.id === prev.id) ||
          cs.plans?.find((p) => p.id === prev.id) ||
          pending.plans?.[0] ||
          null
        );
      });
    } catch (err) {
      if (reqId !== requestSeqRef.current) return;
      setError(`Backend unreachable (${err.message}). Start FastAPI on http://127.0.0.1:8000.`);
    }
  }, [lineFilter]);

  useEffect(() => {
    if (!pollingOn) {
      refreshAll();
      return undefined;
    }
    return startPolling(refreshAll, 5000);
  }, [refreshAll, pollingOn]);

  const runAction = async (label, fn) => {
    setBusyAction(label);
    setError('');
    setNotice('');
    try {
      const res = await fn();
      await refreshAll();
      return res;
    } catch (err) {
      setError(`${label} failed: ${err.message}`);
      return null;
    } finally {
      setBusyAction('');
    }
  };

  const handleLoadSample = () =>
    runAction('Load Sample', async () => {
      const res = await api.loadSampleFixtures();
      setNotice(
        `Loaded ${res.defects_accepted} defects and ${res.timetable_accepted} timetable stops (${res.data_origin}).`
      );
      return res;
    });

  const handleScore = () =>
    runAction('Score', async () => {
      const res = await api.scoreDefects({
        line_direction: lineFilter === 'ALL' ? null : lineFilter,
        include_stage_b: true,
      });
      setNotice(
        `Scored ${res.count} defects (Stage B loaded: ${res.stage_b_loaded ? 'YES' : 'MODEL_MISSING'}, origin: ${res.data_origin}).`
      );
      return res;
    });

  const handleCluster = () =>
    runAction('Cluster', async () => {
      const res = await api.clusterDefects({
        eps_km: Number(epsKm),
        min_samples: 2,
        line_direction: lineFilter === 'ALL' ? null : lineFilter,
      });
      setNotice(
        `Created ${res.count} Shadow Blocks (eps=${res.eps_km} km, mode: ${res.cluster_modes.join(', ') || 'NONE'}).`
      );
      return res;
    });

  const handleOptimize = () =>
    runAction('Optimize', async () => {
      const res = await api.optimizeSchedule({
        time_limit_s: 5.0,
        buffer_min: 15,
        line_direction: lineFilter === 'ALL' ? null : lineFilter,
      });
      setLastSolve(res);
      setNotice(
        `Solved via ${res.solver_used} in ${res.solve_ms} ms (conflicts: ${res.conflict_count}, unscheduled: ${res.unscheduled.length}).`
      );
      return res;
    });

  const handleInjectDelay = () =>
    runAction('Inject Delay', async () => {
      const res = await api.injectDelay({
        initial_delay_min: 18.0,
        follower_gaps_min: [20, 45, 75],
        priority_scores: [100, 75, 50],
      });
      setCascadeResult(res);
      setNotice(
        `Simulated 18m delay cascade in ${res.compute_ms} ms (${res.data_origin}).`
      );
      return res;
    });

  const handleStrategic = () =>
    runAction('26-Week Roll', async () => {
      const res = await api.runStrategicHorizon({ weeks: 26, eps_km: Number(epsKm) });
      setStrategicResult(res);
      setNotice(
        `Strategic roll complete (${res.worker_mode}, ${res.weeks} weeks, ${res.compute_ms} ms, ${res.data_origin}).`
      );
      return res;
    });

  const handleDecision = async (planId, payload) => {
    setBusyAction('Decision');
    try {
      const res = await api.submitPlanDecision(planId, payload);
      setReviewPlan(null);
      setNotice(`Plan ${planId} marked ${res.status} (audit logged).`);
      await refreshAll();
    } finally {
      setBusyAction('');
    }
  };

  const derivedConflicts =
    lastSolve !== null
      ? lastSolve.conflict_count
      : corridor.plans && corridor.plans.length > 0
        ? corridor.plans.reduce((acc, p) => acc + (Number(p.conflict_count) || 0), 0)
        : null;

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <h1>
            Path-Setu <span className="badge badge-ok">{health?.corridor || 'KVZ-NLR'}</span>{' '}
            <span className={originBadgeClass(health?.data_origin)}>
              {health?.data_origin || 'LIVE'}
            </span>
          </h1>
          <div className="brand-sub">
            SCR / GTL · SIH 2026 PS 26027 · Team ViaNova · Strict &lt;{' '}
            {health?.headway_buffer_min ?? 15}m headway · Stage B:{' '}
            {health?.stage_b_model_loaded ? 'LOADED' : 'MODEL_MISSING'}
          </div>
        </div>

        <div className="controls-row">
          <label className="muted" htmlFor="line-filter">
            Line:
          </label>
          <select
            id="line-filter"
            className="select"
            value={lineFilter}
            onChange={(e) => setLineFilter(e.target.value)}
          >
            <option value="ALL">ALL (UP + DN)</option>
            <option value="UP">UP</option>
            <option value="DN">DN</option>
          </select>

          <label className="muted" htmlFor="eps-km">
            eps_km:
          </label>
          <select
            id="eps-km"
            className="select"
            value={epsKm}
            onChange={(e) => setEpsKm(Number(e.target.value))}
          >
            <option value={1.0}>1.0</option>
            <option value={2.0}>2.0</option>
            <option value={3.0}>3.0</option>
          </select>

          <button type="button" className="btn" onClick={() => setPollingOn((v) => !v)}>
            Polling: {pollingOn ? 'ON (5s)' : 'OFF'}
          </button>
        </div>
      </header>

      <div className="controls-row" style={{ marginBottom: 12 }}>
        <button type="button" className="btn" disabled={!!busyAction} onClick={handleLoadSample}>
          1. Load Sample Data
        </button>
        <button type="button" className="btn" disabled={!!busyAction} onClick={handleScore}>
          2. Score (Stage A/B)
        </button>
        <button type="button" className="btn" disabled={!!busyAction} onClick={handleCluster}>
          3. Cluster (DBSCAN)
        </button>
        <button
          type="button"
          className="btn btn-primary"
          disabled={!!busyAction}
          onClick={handleOptimize}
        >
          4. Optimize (CP-SAT)
        </button>
        <button type="button" className="btn" disabled={!!busyAction} onClick={handleInjectDelay}>
          Inject 18m Delay
        </button>
        <button type="button" className="btn" disabled={!!busyAction} onClick={handleStrategic}>
          26-Week Roll
        </button>
        {busyAction && <span className="muted mono">Running {busyAction}...</span>}
      </div>

      {error && <div className="banner-error">{error}</div>}
      {notice && <div className="banner-info">{notice}</div>}

      <section className="kpi-strip">
        <div className="kpi-card">
          <div className="kpi-label">Defects</div>
          <div className="kpi-value">{health?.counts?.defects ?? '—'}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Train Stops</div>
          <div className="kpi-value">{health?.counts?.train_schedule ?? '—'}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Shadow Blocks</div>
          <div className="kpi-value">{health?.counts?.shadow_blocks ?? '—'}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Pending Review</div>
          <div className="kpi-value">{pendingPlans.length}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Last Solver / ms</div>
          <div className="kpi-value" style={{ fontSize: 13 }}>
            {lastSolve
              ? `${lastSolve.solver_used} (${lastSolve.solve_ms} ms)`
              : corridor.plans?.[0]
                ? `${corridor.plans[0].solver_used} (${corridor.plans[0].solve_ms} ms)`
                : '—'}
          </div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Conflicts</div>
          <div
            className="kpi-value"
            style={{
              color:
                derivedConflicts === null
                  ? '#8ea4c9'
                  : derivedConflicts === 0
                    ? '#22c55e'
                    : '#ef4444',
            }}
          >
            {derivedConflicts === null ? '—' : derivedConflicts}
          </div>
        </div>
      </section>

      <div className="main-grid">
        <div className="card">
          <div className="card-header">
            <h2 className="card-title">Corridor Gantt Timeline</h2>
            <span className="muted mono">
              {corridor.plans?.length || 0} plans · {corridor.train_schedule?.length || 0} stops
            </span>
          </div>
          <GanttTimeline
            plans={corridor.plans}
            trainSchedule={corridor.train_schedule}
            headwayBufferMin={corridor.headway_buffer_min || 15}
            selectedPlanId={selectedPlan?.id}
            onSelectPlan={(plan) => {
              const rich = pendingPlans.find((p) => p.id === plan.id) || plan;
              setSelectedPlan(rich);
            }}
          />
        </div>

        <div className="card">
          <div className="card-header">
            <h2 className="card-title">Explainability & Review</h2>
            <span className="muted mono">{selectedPlan?.status || 'IDLE'}</span>
          </div>
          <ExplainabilityCard plan={selectedPlan} onOpenReview={setReviewPlan} />
        </div>
      </div>

      <div className="main-grid">
        <div className="card">
          <div className="card-header">
            <h2 className="card-title">KVZ–NLR Linear Corridor Map</h2>
            <span className="muted mono">UP/DN isolated</span>
          </div>
          <CorridorMap
            defects={corridor.defects}
            shadowBlocks={corridor.shadow_blocks}
            stations={corridor.stations}
          />
        </div>

        <div className="card">
          <div className="card-header">
            <h2 className="card-title">Delay Cascade & Strategic Roll</h2>
            <span className="badge badge-heuristic">HEURISTIC_FALLBACK</span>
          </div>
          {cascadeResult ? (
            <div>
              <div className="muted mono">
                Initial: {cascadeResult.initial_delay_min}m · Compute: {cascadeResult.compute_ms} ms
              </div>
              <div className="cascade-grid">
                {cascadeResult.follower_gaps_min.map((gap, i) => (
                  <div className="cascade-pill" key={gap}>
                    <div className="muted">+{gap}m gap</div>
                    <div style={{ color: '#fca5a5' }}>
                      Base: {cascadeResult.without_system_delays[i]}m
                    </div>
                    <div style={{ color: '#86efac' }}>
                      Co-pilot: {cascadeResult.with_system_delays[i]}m
                    </div>
                  </div>
                ))}
              </div>
              <div className="muted mono" style={{ marginTop: 8 }}>
                Total without: {cascadeResult.total_minutes_without}m · with:{' '}
                {cascadeResult.total_minutes_with}m
              </div>
            </div>
          ) : (
            <div className="muted">Click “Inject 18m Delay” to run live cascade decay.</div>
          )}

          {strategicResult && (
            <div
              style={{
                marginTop: 12,
                paddingTop: 10,
                borderTop: '1px solid #243554',
                fontSize: 12,
              }}
              className="mono"
            >
              <div>
                Strategic ({strategicResult.weeks}w):{' '}
                <strong>{strategicResult.total_projected_blocks}</strong> blocks ·{' '}
                {strategicResult.total_projected_minutes} min
              </div>
              <div className="muted">
                worker_mode={strategicResult.worker_mode} · {strategicResult.compute_ms} ms ·{' '}
                {strategicResult.data_origin}
              </div>
            </div>
          )}
        </div>
      </div>

      <section className="card">
        <div className="card-header">
          <h2 className="card-title">Immutable Plan Audit Log</h2>
          <span className="muted mono">{auditEntries.length} decisions</span>
        </div>
        <AuditLogTable entries={auditEntries} />
      </section>

      <ReviewModal
        plan={reviewPlan}
        onClose={() => setReviewPlan(null)}
        onSubmit={handleDecision}
        submitting={busyAction === 'Decision'}
      />
    </div>
  );
}
