import React from 'react';

function fmtMin(m) {
  const hrs = Math.floor(m / 60);
  const mins = Math.round(m % 60);
  return `${String(hrs).padStart(2, '0')}:${String(mins).padStart(2, '0')}`;
}

const STATUS_STYLE = {
  PENDING_REVIEW: { bg: '#fef3c7', border: '#b45309', fg: '#78350f', label: 'Needs Approval' },
  APPROVED: { bg: '#dcfce7', border: '#15803d', fg: '#14532d', label: 'Approved' },
  MODIFIED: { bg: '#e0f2fe', border: '#0369a1', fg: '#0c4a6e', label: 'Edited' },
  REJECTED: { bg: '#fee2e2', border: '#b91c1c', fg: '#7f1d1d', label: 'Rejected' },
};

const AXIS_TICKS = [0, 4, 8, 12, 16, 20, 24];

function shortBlockLabel(id) {
  const s = String(id || '');
  return s.length > 10 ? s.replace(/^SB-/, '') : s;
}

function placeBlocks(lanePlans) {
  const sorted = [...lanePlans].sort((a, b) => a.start_min - b.start_min || a.end_min - b.end_min);
  const rowEnds = [];
  return sorted.map((plan) => {
    const visualEnd = Math.max(plan.end_min, plan.start_min + 125);
    let row = rowEnds.findIndex((end) => plan.start_min >= end);
    if (row === -1) {
      row = rowEnds.length;
      rowEnds.push(visualEnd);
    } else {
      rowEnds[row] = visualEnd;
    }
    return { plan, row };
  });
}

export default function GanttTimeline({
  plans = [],
  trainSchedule = [],
  headwayBufferMin = 15,
  selectedPlanId,
  onSelectPlan,
  lineFilter = 'ALL',
}) {
  const lanes = lineFilter === 'UP' ? ['UP'] : lineFilter === 'DN' ? ['DN'] : ['UP', 'DN'];

  if (plans.length === 0 && trainSchedule.length === 0) {
    return (
      <div className="empty-state">
        <div className="empty-title">No schedule yet</div>
        <div>
          Click <strong>Generate Safe Plan</strong> above to load corridor data and build a
          conflict-free schedule.
        </div>
      </div>
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div className="legend">
        <span className="legend-item">
          <span
            className="legend-box"
            style={{ background: 'rgba(254, 226, 226, 0.85)', borderColor: '#b91c1c' }}
          />
          Train Quiet Zone (±{headwayBufferMin}m)
        </span>
        <span className="legend-item">
          <span className="legend-box" style={{ background: '#fef3c7', borderColor: '#b45309' }} />
          Needs Approval
        </span>
        <span className="legend-item">
          <span className="legend-box" style={{ background: '#dcfce7', borderColor: '#15803d' }} />
          Approved
        </span>
        <span className="legend-item">
          <span className="legend-box" style={{ background: '#e0f2fe', borderColor: '#0369a1' }} />
          Edited
        </span>
      </div>

      <div className="gantt-scroll">
        <div className="gantt-axis">
          {AXIS_TICKS.map((h) => (
            <span key={h}>{String(h).padStart(2, '0')}:00</span>
          ))}
        </div>

        {lanes.map((dir) => {
          const laneTrains = trainSchedule.filter((t) => t.line_direction === dir);
          const lanePlans = plans.filter((p) => p.line_direction === dir);
          const placed = placeBlocks(lanePlans);
          const rowCount = Math.max(1, placed.reduce((m, item) => Math.max(m, item.row + 1), 0));
          const trackHeight = Math.max(90, 28 + rowCount * 48);

          return (
            <div key={dir} className="gantt-lane">
              <div className="gantt-lane-head">
                <span className={`lane-name ${dir === 'UP' ? 'up' : 'dn'}`}>{dir} Track</span>
                <span className="lane-dir">
                  {dir === 'UP' ? 'Towards Kavali' : 'Towards Nellore'}
                </span>
              </div>

              <div className="gantt-track" style={{ height: trackHeight }}>
                <div className="gantt-grid">
                  {Array.from({ length: 6 }).map((_, idx) => (
                    <div key={idx} />
                  ))}
                </div>

                {/* Red Train Quiet Zones */}
                {laneTrains.map((t) => {
                  const leftPct = (Math.max(0, t.dep_min - headwayBufferMin) / 1440) * 100;
                  const rightPct = (Math.min(1440, t.dep_min + headwayBufferMin) / 1440) * 100;
                  const depPct = (t.dep_min / 1440) * 100;
                  return (
                    <React.Fragment key={t.id}>
                      <div
                        className="quiet-zone"
                        title={`${t.train_name} (${t.train_no}) at ${t.station_code} · ${fmtMin(t.dep_min)} (±${headwayBufferMin}m quiet zone)`}
                        style={{
                          left: `${leftPct}%`,
                          width: `${Math.max(0.5, rightPct - leftPct)}%`,
                        }}
                      />
                      <div className="quiet-line" style={{ left: `${depPct}%` }} />
                    </React.Fragment>
                  );
                })}

                {/* Maintenance Blocks */}
                {placed.map(({ plan: p, row }) => {
                  const leftPct = (p.start_min / 1440) * 100;
                  const widthPct = Math.max(6.8, ((p.end_min - p.start_min) / 1440) * 100);
                  const st = STATUS_STYLE[p.status] || STATUS_STYLE.PENDING_REVIEW;
                  const isSelected = p.id === selectedPlanId;
                  return (
                    <button
                      key={p.id}
                      type="button"
                      onClick={() => onSelectPlan && onSelectPlan(p)}
                      className={`gantt-block ${isSelected ? 'selected' : ''}`}
                      title={`${p.shadow_block_id} · ${fmtMin(p.start_min)} – ${fmtMin(p.end_min)} · ${st.label}`}
                      style={{
                        left: `${leftPct}%`,
                        width: `${Math.min(100 - leftPct, widthPct)}%`,
                        top: 16 + row * 48,
                        background: st.bg,
                        border: `1px solid ${st.border}`,
                        color: st.fg,
                      }}
                    >
                      {shortBlockLabel(p.shadow_block_id)}
                    </button>
                  );
                })}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
