import React from 'react';

function fmtMin(m) {
  const hrs = Math.floor(m / 60);
  const mins = Math.round(m % 60);
  return `${String(hrs).padStart(2, '0')}:${String(mins).padStart(2, '0')}`;
}

const STATUS_COLOR = {
  PENDING_REVIEW: '#f59e0b',
  APPROVED: '#22c55e',
  MODIFIED: '#38bdf8',
  REJECTED: '#ef4444',
};

export default function GanttTimeline({
  plans = [],
  trainSchedule = [],
  headwayBufferMin = 15,
  selectedPlanId,
  onSelectPlan,
}) {
  const lanes = ['UP', 'DN'];
  const hours = [0, 4, 8, 12, 16, 20, 24];

  if (plans.length === 0 && trainSchedule.length === 0) {
    return (
      <div className="empty-state">
        No timetable stops or maintenance blocks loaded yet. Click <strong>Load Sample Data</strong>{' '}
        and run the pipeline.
      </div>
    );
  }

  return (
    <div>
      <div className="muted" style={{ marginBottom: 8 }}>
        24-hour corridor timeline (strict &lt; {headwayBufferMin}m headway buffer shown around train
        departures). Click any block to inspect.
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        {lanes.map((dir) => {
          const laneTrains = trainSchedule.filter((t) => t.line_direction === dir);
          const lanePlans = plans.filter((p) => p.line_direction === dir);

          return (
            <div key={dir}>
              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  marginBottom: 4,
                  fontSize: 12,
                }}
              >
                <span className="mono" style={{ fontWeight: 700, color: dir === 'UP' ? '#60a5fa' : '#a78bfa' }}>
                  {dir} LINE
                </span>
                <span className="muted mono">
                  {laneTrains.length} stops · {lanePlans.length} blocks
                </span>
              </div>

              <div
                style={{
                  position: 'relative',
                  height: 54,
                  background: '#0b1120',
                  border: '1px solid #243554',
                  borderRadius: 8,
                  overflow: 'hidden',
                }}
              >
                {/* Hour gridlines */}
                {hours.map((h) => (
                  <div
                    key={h}
                    style={{
                      position: 'absolute',
                      left: `${(h / 24) * 100}%`,
                      top: 0,
                      bottom: 0,
                      borderLeft: '1px dashed rgba(142,164,201,0.18)',
                    }}
                  />
                ))}

                {/* Train departure headway forbidden bands */}
                {laneTrains.map((t) => {
                  const leftPct = (Math.max(0, t.dep_min - headwayBufferMin) / 1440) * 100;
                  const rightPct = (Math.min(1440, t.dep_min + headwayBufferMin) / 1440) * 100;
                  const depPct = (t.dep_min / 1440) * 100;
                  return (
                    <React.Fragment key={t.id}>
                      <div
                        title={`${t.train_no} ${t.train_name} (${t.station_code}) dep ${fmtMin(t.dep_min)} ±${headwayBufferMin}m`}
                        style={{
                          position: 'absolute',
                          left: `${leftPct}%`,
                          width: `${Math.max(0.4, rightPct - leftPct)}%`,
                          top: 0,
                          bottom: 0,
                          background: 'rgba(239, 68, 68, 0.18)',
                        }}
                      />
                      <div
                        style={{
                          position: 'absolute',
                          left: `${depPct}%`,
                          top: 0,
                          bottom: 0,
                          width: 2,
                          background: '#ef4444',
                          opacity: 0.75,
                        }}
                      />
                    </React.Fragment>
                  );
                })}

                {/* Scheduled Shadow Blocks */}
                {lanePlans.map((p) => {
                  const leftPct = (p.start_min / 1440) * 100;
                  const widthPct = Math.max(1.8, ((p.end_min - p.start_min) / 1440) * 100);
                  const color = STATUS_COLOR[p.status] || '#38bdf8';
                  const isSelected = p.id === selectedPlanId;
                  return (
                    <button
                      key={p.id}
                      type="button"
                      onClick={() => onSelectPlan && onSelectPlan(p)}
                      title={`${p.shadow_block_id} · ${fmtMin(p.start_min)}-${fmtMin(p.end_min)} · ${p.status} · ${p.solver_used}`}
                      style={{
                        position: 'absolute',
                        left: `${leftPct}%`,
                        width: `${widthPct}%`,
                        top: 8,
                        bottom: 8,
                        background: `${color}33`,
                        border: `2px solid ${isSelected ? '#ffffff' : color}`,
                        borderRadius: 6,
                        color: '#e6eefc',
                        fontSize: 10,
                        fontFamily: 'var(--mono)',
                        fontWeight: 700,
                        cursor: 'pointer',
                        padding: '0 4px',
                        whiteSpace: 'nowrap',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                      }}
                    >
                      {p.shadow_block_id}
                    </button>
                  );
                })}
              </div>
            </div>
          );
        })}

        {/* Hour ticks */}
        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10 }} className="muted mono">
          {hours.map((h) => (
            <span key={h}>{String(h).padStart(2, '0')}:00</span>
          ))}
        </div>
      </div>
    </div>
  );
}
