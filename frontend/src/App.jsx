import React, { useCallback, useEffect, useRef, useState } from 'react';
import { api, startPolling } from './api/client.js';
import AuditLogTable from './components/AuditLogTable.jsx';
import CorridorMap from './components/CorridorMap.jsx';
import GanttTimeline from './components/GanttTimeline.jsx';
import {
  AlertIcon,
  CalendarIcon,
  CheckCircleIcon,
  ClockAlertIcon,
  HistoryIcon,
  MapIcon,
  ShieldCheckIcon,
  SlidersIcon,
  SparkIcon,
  TrainIcon,
  WrenchIcon,
} from './components/Icons.jsx';
import ReviewModal from './components/ReviewModal.jsx';

function fmtMin(m) {
  return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(Math.round(m % 60)).padStart(2, '0')}`;
}

function riskMeta(score) {
  const val = Number(score ?? 0);
  if (val >= 70) return { label: 'High', color: 'var(--danger)' };
  if (val >= 45) return { label: 'Medium', color: 'var(--warn)' };
  return { label: 'Low', color: 'var(--safe)' };
}

const DEPT_PLAIN = {
  TMS: 'Track (TMS)',
  SMMS: 'Signals (SMMS)',
  TDMS: 'Power (TDMS)',
};

const NAV_ITEMS = [
  { id: 'schedule', label: 'Schedule', icon: CalendarIcon },
  { id: 'map', label: 'Track Map', icon: MapIcon },
  { id: 'tools', label: 'What-If Tools', icon: SlidersIcon },
  { id: 'history', label: 'History', icon: HistoryIcon },
];

export default function App() {
  const [activeTab, setActiveTab] = useState('schedule');
  const [lineFilter, setLineFilter] = useState('ALL');
  const [epsKm, setEpsKm] = useState(2.0);
  const [pollingOn, setPollingOn] = useState(true);
  const [showTechDetails, setShowTechDetails] = useState(false);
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
  const [delayInput, setDelayInput] = useState(18);
  const [cascadeResult, setCascadeResult] = useState(null);
  const [strategicResult, setStrategicResult] = useState(null);

  const [selectedPlanId, setSelectedPlanId] = useState(null);
  const [reviewPlan, setReviewPlan] = useState(null);
  const [busyLabel, setBusyLabel] = useState('');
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
      if (reqId !== requestSeqRef.current) return;
      setHealth(h);
      setCorridor(cs);
      setPendingPlans(pending.plans || []);
      setAuditEntries(audit.entries || []);
      setError('');
    } catch (err) {
      if (reqId !== requestSeqRef.current) return;
      setError(`Could not reach the Path-Setu backend (${err.message}).`);
    }
  }, [lineFilter]);

  useEffect(() => {
    if (!pollingOn) {
      refreshAll();
      return undefined;
    }
    return startPolling(refreshAll, 5000);
  }, [refreshAll, pollingOn]);

  // One-click workflow: Load (if empty) -> Score -> Group nearby issues -> Build conflict-free schedule
  const handleGeneratePlan = async (overrideEps) => {
    const radius = Number(overrideEps ?? epsKm);
    setError('');
    setNotice('');
    try {
      if (!health || (health.counts?.defects || 0) === 0 || (health.counts?.train_schedule || 0) === 0) {
        setBusyLabel('Loading demo data...');
        await api.loadSampleFixtures();
      }
      setBusyLabel('Checking risk scores...');
      await api.scoreDefects({ line_direction: null, include_stage_b: true });

      setBusyLabel('Grouping nearby issues...');
      await api.clusterDefects({ eps_km: radius, min_samples: 2, line_direction: null });

      setBusyLabel('Building safe schedule...');
      const res = await api.optimizeSchedule({
        time_limit_s: 5.0,
        buffer_min: 15,
        line_direction: null,
      });
      setLastSolve(res);
      await refreshAll();
      setNotice(
        res.conflict_count === 0
          ? `Safe plan ready — ${res.plans.length} blocks scheduled with 0 train conflicts.`
          : `Plan updated with ${res.conflict_count} conflict(s) to review.`
      );
    } catch (err) {
      setError(`Could not generate plan: ${err.message}`);
    } finally {
      setBusyLabel('');
    }
  };

  const handleQuickApprove = async (plan) => {
    setBusyLabel(`Approving ${plan.shadow_block_id}...`);
    setError('');
    setNotice('');
    try {
      await api.submitPlanDecision(plan.id, {
        actor: 'Sr.DEN/GTL',
        decision: 'APPROVED',
        reason_code: 'WINDOW_CLEAR_VERIFIED',
        notes: 'Approved via Schedule queue',
      });
      await refreshAll();
      setNotice(`Approved ${plan.shadow_block_id} (${fmtMin(plan.start_min)} – ${fmtMin(plan.end_min)}).`);
    } catch (err) {
      setError(`Approval failed: ${err.message}`);
    } finally {
      setBusyLabel('');
    }
  };

  const handleDecision = async (planId, payload) => {
    setBusyLabel('Saving decision...');
    try {
      const res = await api.submitPlanDecision(planId, payload);
      setReviewPlan(null);
      await refreshAll();
      const verb =
        res.status === 'APPROVED'
          ? 'Approved'
          : res.status === 'MODIFIED'
            ? 'Updated'
            : 'Rejected';
      setNotice(`${verb} plan ${planId} and recorded it in History.`);
    } finally {
      setBusyLabel('');
    }
  };

  const handleSimulateDelay = async () => {
    const mins = Math.max(1, Number(delayInput) || 18);
    setBusyLabel('Running simulation...');
    setError('');
    try {
      const res = await api.injectDelay({
        initial_delay_min: mins,
        follower_gaps_min: [20, 45, 75],
        priority_scores: [100, 75, 50],
      });
      setCascadeResult(res);
    } catch (err) {
      setError(`Simulation failed: ${err.message}`);
    } finally {
      setBusyLabel('');
    }
  };

  const handleRunForecast = async () => {
    setBusyLabel('Running 6-month forecast...');
    setError('');
    try {
      const res = await api.runStrategicHorizon({ weeks: 26, eps_km: Number(epsKm) });
      setStrategicResult(res);
    } catch (err) {
      setError(`Forecast failed: ${err.message}`);
    } finally {
      setBusyLabel('');
    }
  };

  const openPlanModal = (plan) => {
    const rich = pendingPlans.find((p) => p.id === plan.id) || plan;
    setSelectedPlanId(rich.id);
    setReviewPlan(rich);
  };

  const derivedConflicts =
    lastSolve !== null
      ? lastSolve.conflict_count
      : corridor.plans && corridor.plans.length > 0
        ? corridor.plans.reduce((acc, p) => acc + (Number(p.conflict_count) || 0), 0)
        : 0;

  const issueCount = health?.counts?.defects ?? corridor.defects?.length ?? 0;
  const blockCount = health?.counts?.shadow_blocks ?? corridor.shadow_blocks?.length ?? 0;
  const approvedCount = auditEntries.filter((e) => e.decision === 'APPROVED').length;
  const editedCount = auditEntries.filter((e) => e.decision === 'MODIFIED').length;
  const rejectedCount = auditEntries.filter((e) => e.decision === 'REJECTED').length;

  const maxCascadeDelay = cascadeResult
    ? Math.max(1, ...cascadeResult.without_system_delays, ...cascadeResult.with_system_delays)
    : 1;

  const cascadePct =
    cascadeResult && cascadeResult.total_minutes_without > 0
      ? Math.round(
          ((cascadeResult.total_minutes_without - cascadeResult.total_minutes_with) /
            cascadeResult.total_minutes_without) *
            100
        )
      : 0;

  const maxWeekBlocks = strategicResult?.weekly_roll?.length
    ? Math.max(1, ...strategicResult.weekly_roll.map((w) => w.scheduled_blocks || 1))
    : 1;

  return (
    <div className="shell">
      {/* Clean 4-Item Left Sidebar */}
      <aside className="sidebar">
        <div className="sidebar-top">
          <div className="brand">
            <div className="brand-mark">
              <TrainIcon size={20} />
            </div>
            <div>
              <div className="brand-name">Path-Setu</div>
              <div className="brand-sub">Track Maintenance</div>
            </div>
          </div>

          <nav className="nav-list" aria-label="Main Navigation">
            {NAV_ITEMS.map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                type="button"
                className={`nav-item ${activeTab === id ? 'active' : ''}`}
                onClick={() => setActiveTab(id)}
              >
                <span className="nav-item-left">
                  <Icon size={18} />
                  <span>{label}</span>
                </span>
                {id === 'schedule' && pendingPlans.length > 0 && (
                  <span className="nav-count">{pendingPlans.length}</span>
                )}
              </button>
            ))}
          </nav>
        </div>

        <footer className="sidebar-footer">
          <div style={{ fontWeight: 600, color: 'var(--text)' }}>Kavali – Nellore · 50 km</div>
          <div className="footer-status">
            <span className="status-dot safe" />
            <span>Demo Data · Safe Mode</span>
          </div>
          <button
            type="button"
            className="text-link-btn"
            onClick={() => setShowTechDetails((v) => !v)}
          >
            {showTechDetails ? 'Hide Technical Details' : 'Technical Details'}
          </button>
          {showTechDetails && (
            <div className="tech-drawer">
              <div>SCR / GTL · {health?.corridor || 'KVZ-NLR'}</div>
              <div>Origin: {health?.data_origin || 'SYNTHETIC_SEEDED'}</div>
              <div>Safety: &lt; {health?.headway_buffer_min ?? 15}m headway</div>
              <div>AI Model: {health?.stage_b_model_loaded ? 'LOADED' : 'MODEL_MISSING'}</div>
              <div>Solver: {lastSolve?.solver_used || corridor.plans?.[0]?.solver_used || 'OR_TOOLS_CPSAT'}</div>
              <div>Worker: {health?.celery_available ? 'CELERY' : 'LOCAL_SYNC_FALLBACK'}</div>
              <button
                type="button"
                className="text-link-btn"
                style={{ fontSize: 11, marginTop: 4 }}
                onClick={() => setPollingOn((v) => !v)}
              >
                Auto-refresh: {pollingOn ? 'ON (5s)' : 'OFF'}
              </button>
            </div>
          )}
        </footer>
      </aside>

      {/* Spacious Main Content */}
      <main className="main-area">
        <div className="main-inner">
          {error && (
            <div className="banner error" role="alert">
              <AlertIcon size={16} />
              <span>{error}</span>
            </div>
          )}
          {notice && (
            <div className="banner info" role="status">
              <CheckCircleIcon size={16} />
              <span>{notice}</span>
            </div>
          )}

          {/* ========== VIEW 1: SCHEDULE (DEFAULT HOME) ========== */}
          {activeTab === 'schedule' && (
            <>
              <header className="page-header">
                <div>
                  <h1 className="page-title">Today&apos;s Maintenance Schedule</h1>
                  <div className="page-status">
                    {derivedConflicts === 0 ? (
                      <span className="status-ok-inline">
                        <CheckCircleIcon size={16} />
                        All conflicts cleared
                      </span>
                    ) : (
                      <span className="status-bad-inline">
                        <AlertIcon size={16} />
                        {derivedConflicts} conflict{derivedConflicts === 1 ? '' : 's'} found
                      </span>
                    )}
                    <span aria-hidden="true">·</span>
                    <span>
                      {corridor.plans?.length || 0} scheduled blocks · {corridor.train_schedule?.length || 0} train stops
                    </span>
                  </div>
                </div>

                <div className="header-actions">
                  <div className="pill-group" role="group" aria-label="Track Filter">
                    {[
                      { val: 'ALL', label: 'All Tracks' },
                      { val: 'UP', label: 'UP Track' },
                      { val: 'DN', label: 'DN Track' },
                    ].map((opt) => (
                      <button
                        key={opt.val}
                        type="button"
                        className={`pill-btn ${lineFilter === opt.val ? 'active' : ''}`}
                        onClick={() => setLineFilter(opt.val)}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>

                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={!!busyLabel}
                    onClick={() => handleGeneratePlan()}
                  >
                    <SparkIcon size={16} />
                    {busyLabel || 'Generate Safe Plan'}
                  </button>
                </div>
              </header>

              {/* 3 Large, Friendly KPI Cards */}
              <section className="kpi-grid-3" aria-label="Schedule Summary">
                <article className="kpi-card">
                  <div className="kpi-top">
                    <span>Needs Your Approval</span>
                    <span style={{ color: 'var(--warn)' }}>
                      <ClockAlertIcon />
                    </span>
                  </div>
                  <div className="kpi-bottom">
                    <span className="kpi-num">{pendingPlans.length}</span>
                    <span className="kpi-hint">
                      {pendingPlans.length === 1 ? 'block ready' : 'blocks ready'} for review
                    </span>
                  </div>
                </article>

                <article className={`kpi-card ${derivedConflicts === 0 ? 'safe' : 'danger'}`}>
                  <div className="kpi-top">
                    <span>Safety Check</span>
                    <ShieldCheckIcon />
                  </div>
                  <div className="kpi-bottom">
                    <span className="kpi-num">
                      {derivedConflicts} {derivedConflicts === 1 ? 'Conflict' : 'Conflicts'}
                    </span>
                    <span className="kpi-hint">
                      {derivedConflicts === 0 ? 'All Clear' : 'Needs adjustment'}
                    </span>
                  </div>
                </article>

                <article className="kpi-card">
                  <div className="kpi-top">
                    <span>Track Issues</span>
                    <span style={{ color: 'var(--primary)' }}>
                      <WrenchIcon />
                    </span>
                  </div>
                  <div className="kpi-bottom">
                    <span className="kpi-num">{issueCount}</span>
                    <span className="kpi-hint">
                      grouped into {blockCount} {blockCount === 1 ? 'block' : 'blocks'}
                    </span>
                  </div>
                </article>
              </section>

              {/* Roomy 24h Schedule Timeline */}
              <section className="card" aria-label="Today's Track Schedule">
                <div className="card-head">
                  <div>
                    <h2 className="card-title">Today&apos;s Track Schedule (00:00 – 24:00)</h2>
                    <p className="card-sub">
                      Click any maintenance block to inspect or edit. Red bands mark ±15-minute
                      train quiet zones.
                    </p>
                  </div>
                </div>
                <GanttTimeline
                  plans={corridor.plans}
                  trainSchedule={corridor.train_schedule}
                  headwayBufferMin={corridor.headway_buffer_min || 15}
                  selectedPlanId={selectedPlanId}
                  lineFilter={lineFilter}
                  onSelectPlan={openPlanModal}
                />
              </section>

              {/* Simple Approval Queue Card Grid */}
              <section aria-label="Approval Queue" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div className="section-head">
                  <div>
                    <h2 className="section-title">Approval Queue</h2>
                    <p className="card-sub">
                      Approve safe blocks in one click, or inspect and shift their time window.
                    </p>
                  </div>
                  <span className="badge badge-neutral">
                    {pendingPlans.length} pending
                  </span>
                </div>

                {pendingPlans.length === 0 ? (
                  <div className="empty-state">
                    <div className="empty-title">All caught up!</div>
                    <div>
                      No blocks are waiting for approval right now. Click{' '}
                      <strong>Generate Safe Plan</strong> to refresh the schedule.
                    </div>
                  </div>
                ) : (
                  <div className="queue-grid">
                    {pendingPlans.map((plan) => {
                      const primary = (plan.tasks || [])[0];
                      const score = primary?.score ?? 50;
                      const risk = riskMeta(score);
                      const isSelected = plan.id === selectedPlanId;
                      return (
                        <article
                          key={plan.id}
                          className={`queue-card ${isSelected ? 'selected' : ''}`}
                        >
                          <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                            <div>
                              <h3 className="queue-card-title">
                                Block {plan.shadow_block_id} · {plan.line_direction} Track
                              </h3>
                              <div className="queue-card-meta">
                                {fmtMin(plan.start_min)} – {fmtMin(plan.end_min)} · km{' '}
                                {plan.km_start}
                                {plan.km_end !== plan.km_start ? `–${plan.km_end}` : ''}
                              </div>
                            </div>

                            <div>
                              <div className="risk-row">
                                <span className="muted">Risk Score</span>
                                <span style={{ color: risk.color }}>
                                  {risk.label} · {score}/100
                                </span>
                              </div>
                              <div className="risk-track">
                                <div
                                  className="risk-fill"
                                  style={{
                                    width: `${Math.max(4, Math.min(100, score))}%`,
                                    background: risk.color,
                                  }}
                                />
                              </div>
                            </div>
                          </div>

                          <div className="queue-card-actions">
                            <button
                              type="button"
                              className="btn btn-primary btn-sm"
                              disabled={!!busyLabel}
                              onClick={() => handleQuickApprove(plan)}
                            >
                              Approve
                            </button>
                            <button
                              type="button"
                              className="btn btn-sm"
                              onClick={() => openPlanModal(plan)}
                            >
                              Inspect / Edit
                            </button>
                          </div>
                        </article>
                      );
                    })}
                  </div>
                )}
              </section>
            </>
          )}

          {/* ========== VIEW 2: TRACK MAP ========== */}
          {activeTab === 'map' && (
            <>
              <header className="page-header">
                <div>
                  <h1 className="page-title">Track Map</h1>
                  <div className="page-status">
                    <span>Kavali to Nellore (50 km) · UP and DN tracks kept strictly separate</span>
                  </div>
                </div>

                <div className="header-actions">
                  <div className="pill-group" role="group" aria-label="Grouping Distance">
                    {[1.0, 2.0, 3.0].map((val) => (
                      <button
                        key={val}
                        type="button"
                        className={`pill-btn ${epsKm === val ? 'active' : ''}`}
                        onClick={() => setEpsKm(val)}
                      >
                        Group {val} km
                      </button>
                    ))}
                  </div>
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={!!busyLabel}
                    onClick={() => handleGeneratePlan(epsKm)}
                  >
                    {busyLabel || 'Regroup & Update Plan'}
                  </button>
                </div>
              </header>

              <section className="card">
                <div className="card-head">
                  <div>
                    <h2 className="card-title">Corridor Overview</h2>
                    <p className="card-sub">
                      Hover over any dot or dashed zone to see the issue and work block details.
                    </p>
                  </div>
                  <span className="badge badge-neutral">
                    {corridor.defects?.length || 0} issues · {corridor.shadow_blocks?.length || 0} blocks
                  </span>
                </div>
                <CorridorMap
                  defects={corridor.defects}
                  shadowBlocks={corridor.shadow_blocks}
                  stations={corridor.stations}
                />
              </section>

              <section className="card">
                <div className="card-head">
                  <div>
                    <h2 className="card-title">All Track Issues</h2>
                    <p className="card-sub">Combined defects reported from Track, Signals, and Power teams.</p>
                  </div>
                </div>
                {corridor.defects.length === 0 ? (
                  <div className="empty-state">No track issues loaded yet.</div>
                ) : (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Issue</th>
                          <th>Team</th>
                          <th>Track</th>
                          <th>Location</th>
                          <th>Severity</th>
                          <th>Description</th>
                        </tr>
                      </thead>
                      <tbody>
                        {corridor.defects.map((d) => (
                          <tr key={d.id}>
                            <td className="mono" style={{ fontWeight: 600 }}>
                              {d.id}
                            </td>
                            <td>{DEPT_PLAIN[d.source_dept] || d.source_dept}</td>
                            <td>{d.line_direction} Track</td>
                            <td className="mono">km {d.km_post}</td>
                            <td>
                              <span
                                className={`badge ${
                                  d.severity === 'A'
                                    ? 'badge-danger'
                                    : d.severity === 'B'
                                      ? 'badge-warn'
                                      : 'badge-safe'
                                }`}
                              >
                                Level {d.severity}
                              </span>
                            </td>
                            <td className="muted">{d.description || '—'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            </>
          )}

          {/* ========== VIEW 3: WHAT-IF TOOLS ========== */}
          {activeTab === 'tools' && (
            <>
              <header className="page-header">
                <div>
                  <h1 className="page-title">What-If Tools</h1>
                  <div className="page-status">
                    <span>Test train delays and preview upcoming maintenance workload (simulated estimates)</span>
                  </div>
                </div>
              </header>

              <div className="two-col">
                <section className="card">
                  <div className="card-head">
                    <div>
                      <h2 className="card-title">Delay Simulator</h2>
                      <p className="card-sub">
                        See how a delayed train ripples across the next three trains.
                      </p>
                    </div>
                    <span className="badge badge-warn">Simulated Estimate</span>
                  </div>

                  <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
                    <div className="form-field" style={{ width: 150 }}>
                      <label className="form-label" htmlFor="delay-mins">
                        Initial Delay (min)
                      </label>
                      <input
                        id="delay-mins"
                        type="number"
                        min="1"
                        max="180"
                        className="input mono"
                        value={delayInput}
                        onChange={(e) => setDelayInput(e.target.value)}
                      />
                    </div>
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={!!busyLabel}
                      onClick={handleSimulateDelay}
                    >
                      {busyLabel === 'Running simulation...' ? 'Simulating...' : 'Run Simulation'}
                    </button>
                  </div>

                  {cascadeResult ? (
                    <>
                      <div className="banner info">
                        <CheckCircleIcon size={16} />
                        <span>
                          Total follow-on delay drops from{' '}
                          <strong>{Number(cascadeResult.total_minutes_without).toFixed(1)} min</strong>{' '}
                          to{' '}
                          <strong>{Number(cascadeResult.total_minutes_with).toFixed(1)} min</strong>{' '}
                          (<strong>{cascadePct}% less</strong>).
                        </span>
                      </div>

                      <div className="legend">
                        <span className="legend-item">
                          <span
                            className="legend-box"
                            style={{ background: 'rgba(185, 28, 28, 0.72)' }}
                          />
                          Without Path-Setu
                        </span>
                        <span className="legend-item">
                          <span className="legend-box" style={{ background: 'var(--primary)' }} />
                          With Path-Setu
                        </span>
                      </div>

                      <div className="sim-bars">
                        {cascadeResult.follower_gaps_min.map((gap, i) => {
                          const base = Number(cascadeResult.without_system_delays[i] ?? 0);
                          const saved = Number(cascadeResult.with_system_delays[i] ?? 0);
                          return (
                            <div key={gap} className="sim-row">
                              <span className="muted" style={{ fontSize: 13 }}>
                                +{gap}m train
                              </span>
                              <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                                <div className="sim-track">
                                  <div
                                    className="sim-fill-base"
                                    style={{ width: `${(base / maxCascadeDelay) * 100}%` }}
                                  />
                                </div>
                                <div className="sim-track">
                                  <div
                                    className="sim-fill-copilot"
                                    style={{ width: `${(saved / maxCascadeDelay) * 100}%` }}
                                  />
                                </div>
                              </div>
                              <span className="mono" style={{ fontSize: 12, textAlign: 'right' }}>
                                {base.toFixed(1)}m / {saved.toFixed(1)}m
                              </span>
                            </div>
                          );
                        })}
                      </div>
                    </>
                  ) : (
                    <div className="empty-state">
                      Choose a delay above and click <strong>Run Simulation</strong>.
                    </div>
                  )}
                </section>

                <section className="card">
                  <div className="card-head">
                    <div>
                      <h2 className="card-title">6-Month Forecast (26 Weeks)</h2>
                      <p className="card-sub">
                        Estimate how many maintenance blocks you will need over the next half year.
                      </p>
                    </div>
                    <span className="badge badge-warn">Projected Estimate</span>
                  </div>

                  <div>
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={!!busyLabel}
                      onClick={handleRunForecast}
                    >
                      {busyLabel === 'Running 6-month forecast...'
                        ? 'Calculating...'
                        : 'Run 6-Month Forecast'}
                    </button>
                  </div>

                  {strategicResult ? (
                    <>
                      <div className="forecast-summary">
                        <div className="mini-stat">
                          <div className="mini-stat-label">Planned Blocks</div>
                          <div className="mini-stat-val">
                            {strategicResult.total_projected_blocks}
                          </div>
                        </div>
                        <div className="mini-stat">
                          <div className="mini-stat-label">Total Track Hours</div>
                          <div className="mini-stat-val">
                            {Math.round(strategicResult.total_projected_minutes / 60)} hrs
                          </div>
                        </div>
                      </div>

                      <div>
                        <div className="muted" style={{ fontSize: 12, marginBottom: 6 }}>
                          Weekly blocks across 26 weeks
                        </div>
                        <div className="spark-bars" role="img" aria-label="26-week maintenance block forecast">
                          {(strategicResult.weekly_roll || []).map((w) => (
                            <div
                              key={w.week}
                              className="spark-bar"
                              style={{
                                height: `${Math.max(12, ((w.scheduled_blocks || 1) / maxWeekBlocks) * 100)}%`,
                              }}
                              title={`Week ${w.week}: ${w.scheduled_blocks} blocks`}
                            />
                          ))}
                        </div>
                      </div>
                    </>
                  ) : (
                    <div className="empty-state">
                      Click <strong>Run 6-Month Forecast</strong> to view projected weekly workload.
                    </div>
                  )}
                </section>
              </div>
            </>
          )}

          {/* ========== VIEW 4: HISTORY ========== */}
          {activeTab === 'history' && (
            <>
              <header className="page-header">
                <div>
                  <h1 className="page-title">Decision History</h1>
                  <div className="page-status">
                    <span>Permanent record of every approval, time edit, and rejection.</span>
                  </div>
                </div>

                <div className="header-actions">
                  <span className="badge badge-safe">{approvedCount} Approved</span>
                  <span className="badge badge-info">{editedCount} Edited</span>
                  <span className="badge badge-danger">{rejectedCount} Rejected</span>
                </div>
              </header>

              <section className="card">
                <AuditLogTable entries={auditEntries} />
              </section>
            </>
          )}
        </div>
      </main>

      <ReviewModal
        plan={reviewPlan}
        onClose={() => setReviewPlan(null)}
        onSubmit={handleDecision}
        submitting={busyLabel === 'Saving decision...'}
      />
    </div>
  );
}
