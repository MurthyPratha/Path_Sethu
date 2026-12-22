import React from 'react';

function fmtMin(m) {
  return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(Math.round(m % 60)).padStart(2, '0')}`;
}

function originBadgeClass(origin) {
  if (origin === 'VERIFIED_REAL') return 'badge badge-verified';
  if (origin === 'HEURISTIC_FALLBACK') return 'badge badge-heuristic';
  return 'badge badge-synthetic';
}

const SEG_COLORS = {
  severity: '#ef4444',
  gmt: '#f59e0b',
  age: '#38bdf8',
  tsr: '#a78bfa',
  criticality: '#22c55e',
};

export default function ExplainabilityCard({ plan, onOpenReview }) {
  if (!plan) {
    return (
      <div className="empty-state">
        Select a block on the timeline or queue to inspect Stage A/B scoring breakdown and safety
        metadata.
      </div>
    );
  }

  const tasks = plan.tasks || [];
  const primary = tasks[0];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
        <div>
          <div className="mono" style={{ fontWeight: 700, fontSize: 15 }}>
            {plan.shadow_block_id}
          </div>
          <div className="muted mono">
            {plan.line_direction} · {fmtMin(plan.start_min)}–{fmtMin(plan.end_min)} ·{' '}
            {plan.km_start}–{plan.km_end} km
          </div>
        </div>
        <span className={originBadgeClass(plan.data_origin)}>{plan.data_origin}</span>
      </div>

      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
        <span className="badge badge-ok">{plan.solver_used}</span>
        <span className="badge badge-ok">{plan.cluster_mode}</span>
        <span className={plan.conflict_count === 0 ? 'badge badge-verified' : 'badge badge-bad'}>
          conflicts: {plan.conflict_count}
        </span>
      </div>

      {primary && (
        <div
          style={{
            background: '#0b1120',
            border: '1px solid #243554',
            borderRadius: 8,
            padding: 10,
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12 }}>
            <strong>
              Top Defect: <span className="mono">{primary.id}</span> ({primary.source_dept})
            </strong>
            <span className="mono" style={{ fontWeight: 700 }}>
              Stage A: {primary.score}/100
            </span>
          </div>

          <div className="bar-track">
            {Object.entries(primary.breakdown || {}).map(([k, val]) => (
              <div
                key={k}
                title={`${k}: ${val}`}
                style={{
                  width: `${Math.min(100, Number(val))}%`,
                  background: SEG_COLORS[k] || '#38bdf8',
                }}
              />
            ))}
          </div>

          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, fontSize: 11 }} className="mono muted">
            {Object.entries(primary.breakdown || {}).map(([k, val]) => (
              <span key={k} style={{ color: SEG_COLORS[k] }}>
                {k}:{val}
              </span>
            ))}
          </div>

          <div style={{ marginTop: 8, fontSize: 12 }}>
            Stage B XGBoost:{' '}
            {primary.stage_b?.status === 'OK' ? (
              <span className="mono">
                <strong>{(primary.stage_b.failure_prob * 100).toFixed(1)}%</strong> ({primary.stage_b.data_origin})
              </span>
            ) : (
              <span className="badge badge-synthetic">{primary.stage_b?.status || 'MODEL_MISSING'}</span>
            )}
          </div>
        </div>
      )}

      <div className="muted" style={{ fontSize: 11 }}>
        Bundled tasks ({(plan.task_ids || []).length}):{' '}
        <span className="mono">{(plan.task_ids || []).join(', ') || '—'}</span>
      </div>

      {!primary && (
        <div className="muted" style={{ fontSize: 11 }}>
          Detailed factor breakdown is shown for <span className="mono">PENDING_REVIEW</span> plans.
        </div>
      )}

      {onOpenReview && plan.status === 'PENDING_REVIEW' && (
        <button type="button" className="btn btn-primary" onClick={() => onOpenReview(plan)}>
          Review / Approve / Modify Block
        </button>
      )}
    </div>
  );
}
