import React from 'react';
import { ClipboardIcon } from './Icons.jsx';

function fmtMin(m) {
  return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(Math.round(m % 60)).padStart(2, '0')}`;
}

function originBadgeClass(origin) {
  if (origin === 'VERIFIED_REAL') return 'badge badge-safe';
  if (origin === 'HEURISTIC_FALLBACK') return 'badge badge-info';
  return 'badge badge-warn';
}

function statusBadgeClass(status) {
  if (status === 'APPROVED') return 'badge badge-safe';
  if (status === 'MODIFIED') return 'badge badge-info';
  if (status === 'REJECTED') return 'badge badge-danger';
  return 'badge badge-warn';
}

function taskChipClass(taskId) {
  const s = String(taskId || '');
  if (s.includes('SMMS')) return 'badge badge-safe';
  if (s.includes('TDMS')) return 'badge badge-warn';
  return 'badge badge-info';
}

const SEG_META = [
  { key: 'severity', label: 'SEV', color: '#ac3400' },
  { key: 'gmt', label: 'GMT', color: '#b45309' },
  { key: 'age', label: 'AGE', color: '#1b4332' },
  { key: 'tsr', label: 'TSR', color: '#0369a1' },
  { key: 'criticality', label: 'CRIT', color: '#15803d' },
];

export default function ExplainabilityCard({ plan, onOpenReview }) {
  if (!plan) {
    return (
      <div className="empty-state">
        Click any Shadow Block bar on the <strong>Corridor Gantt Timeline</strong> to inspect Stage
        A/B scoring factors, solver provenance, and human-in-the-loop review controls.
      </div>
    );
  }

  const tasks = plan.tasks || [];
  const primary = tasks[0];
  const breakdown = primary?.breakdown || {};

  return (
    <div className="inspector-body">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
        <div>
          <div className="display" style={{ fontSize: 16, fontWeight: 700 }}>
            {plan.shadow_block_id}
          </div>
          <div className="mono" style={{ fontSize: 11, color: 'var(--primary)', marginTop: 2 }}>
            {plan.line_direction} LINE · {fmtMin(plan.start_min)}–{fmtMin(plan.end_min)}
          </div>
        </div>
        <span className={statusBadgeClass(plan.status)}>{plan.status}</span>
      </div>

      <div className="meta-box">
        <div>
          <span className="meta-kicker">KM Span</span>
          <span className="mono" style={{ fontSize: 12, fontWeight: 600 }}>
            {plan.km_start}–{plan.km_end} km
          </span>
        </div>
        <div>
          <span className="meta-kicker">Conflicts</span>
          <span className={plan.conflict_count === 0 ? 'badge badge-safe' : 'badge badge-danger'}>
            {plan.conflict_count} {plan.conflict_count === 1 ? 'Conflict' : 'Conflicts'}
          </span>
        </div>
        <div className="meta-box-badges">
          <span className={originBadgeClass(plan.data_origin)}>{plan.data_origin}</span>
          <span className="badge badge-neutral">{plan.solver_used}</span>
          {plan.cluster_mode && <span className="badge badge-neutral">{plan.cluster_mode}</span>}
        </div>
      </div>

      {primary ? (
        <>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' }}>
              <span style={{ fontSize: 12, fontWeight: 600 }}>
                Top Defect Stage A (<span className="mono">{primary.id}</span> · {primary.source_dept})
              </span>
              <span className="mono" style={{ fontSize: 13, fontWeight: 700, color: 'var(--primary)' }}>
                {primary.score}/100
              </span>
            </div>

            <div
              className="bar-track"
              role="img"
              aria-label={`Stage A criticality score ${primary.score} out of 100`}
            >
              {SEG_META.map(({ key, label, color }) => {
                const val = Number(breakdown[key] ?? 0);
                if (val <= 0) return null;
                return (
                  <div
                    key={key}
                    title={`${label}: ${val}`}
                    style={{ width: `${Math.min(100, val)}%`, background: color, height: '100%' }}
                  />
                );
              })}
            </div>

            <div className="factor-grid">
              {SEG_META.map(({ key, label, color }) => (
                <div className="factor-cell" key={key}>
                  <span className="factor-cell-label" style={{ color }}>
                    {label}
                  </span>
                  <span className="factor-cell-val">{breakdown[key] ?? 0}</span>
                </div>
              ))}
            </div>
          </div>

          <div className="stage-b-box">
            <div>
              <div style={{ fontSize: 12, fontWeight: 600 }}>Stage B XGBoost Failure Prob</div>
              <div style={{ marginTop: 4 }}>
                {primary.stage_b?.status === 'OK' ? (
                  <span className={originBadgeClass(primary.stage_b.data_origin)}>
                    {primary.stage_b.data_origin}
                  </span>
                ) : (
                  <span className="badge badge-warn">
                    {primary.stage_b?.status || 'MODEL_MISSING'}
                  </span>
                )}
              </div>
            </div>
            {primary.stage_b?.status === 'OK' ? (
              <div className="stage-b-value">
                {(primary.stage_b.failure_prob * 100).toFixed(1)}%
              </div>
            ) : (
              <div className="mono muted" style={{ fontSize: 12 }}>
                N/A
              </div>
            )}
          </div>
        </>
      ) : (
        <div className="empty-state" style={{ padding: 12 }}>
          Detailed Stage A/B breakdown is attached to <span className="mono">PENDING_REVIEW</span>{' '}
          plans.
        </div>
      )}

      <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
        <span className="meta-kicker">
          Bundled Task IDs ({(plan.task_ids || []).length})
        </span>
        <div className="task-chips">
          {(plan.task_ids || []).length > 0 ? (
            plan.task_ids.map((tid) => (
              <span key={tid} className={taskChipClass(tid)}>
                {tid}
              </span>
            ))
          ) : (
            <span className="muted mono">—</span>
          )}
        </div>
      </div>

      {onOpenReview && plan.status === 'PENDING_REVIEW' && (
        <div style={{ marginTop: 'auto', paddingTop: 6 }}>
          <button
            type="button"
            className="btn btn-secondary btn-block"
            onClick={() => onOpenReview(plan)}
          >
            <ClipboardIcon size={15} />
            Review / Approve / Modify Block
          </button>
        </div>
      )}
    </div>
  );
}
