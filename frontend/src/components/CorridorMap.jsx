import React from 'react';

const DEPT_COLOR = {
  TMS: '#38bdf8',
  SMMS: '#f59e0b',
  TDMS: '#22c55e',
};

export default function CorridorMap({
  defects = [],
  shadowBlocks = [],
  stations = ['KVZ', 'TTU', 'BTTR', 'SKM', 'NLR'],
}) {
  if (defects.length === 0) {
    return (
      <div className="empty-state">
        No defects plotted yet. Load or ingest defect records to view the KVZ–NLR corridor.
      </div>
    );
  }

  const kmValues = defects.map((d) => Number(d.km_post));
  const minKm = Math.floor(Math.min(...kmValues, 175) - 2);
  const maxKm = Math.ceil(Math.max(...kmValues, 225) + 2);
  const span = Math.max(1, maxKm - minKm);
  const toPct = (km) => ((Number(km) - minKm) / span) * 100;

  return (
    <div>
      <div style={{ display: 'flex', gap: 12, marginBottom: 8, fontSize: 11 }} className="muted">
        {Object.entries(DEPT_COLOR).map(([dept, col]) => (
          <span key={dept} style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
            <span style={{ width: 9, height: 9, borderRadius: '50%', background: col, display: 'inline-block' }} />
            {dept}
          </span>
        ))}
        <span className="mono" style={{ marginLeft: 'auto' }}>
          {minKm}–{maxKm} km
        </span>
      </div>

      {['UP', 'DN'].map((dir) => {
        const laneDefects = defects.filter((d) => d.line_direction === dir);
        const laneBlocks = shadowBlocks.filter((b) => b.line_direction === dir);

        return (
          <div key={dir} style={{ marginBottom: 12 }}>
            <div className="mono" style={{ fontSize: 11, fontWeight: 700, marginBottom: 4, color: dir === 'UP' ? '#60a5fa' : '#a78bfa' }}>
              {dir} TRACK ({laneDefects.length} defects · {laneBlocks.length} blocks)
            </div>
            <div
              style={{
                position: 'relative',
                height: 38,
                background: '#0b1120',
                border: '1px solid #243554',
                borderRadius: 8,
              }}
            >
              {/* Track center rail */}
              <div
                style={{
                  position: 'absolute',
                  left: 0,
                  right: 0,
                  top: '50%',
                  height: 2,
                  background: '#2c4268',
                }}
              />

              {/* Shadow block spans */}
              {laneBlocks.map((b) => {
                const leftPct = toPct(b.km_start);
                const widthPct = Math.max(1.2, toPct(b.km_end) - leftPct);
                return (
                  <div
                    key={b.id}
                    title={`${b.id} (${b.km_start}–${b.km_end} km) · ${b.cluster_mode} · ${b.task_ids.join(', ')}`}
                    style={{
                      position: 'absolute',
                      left: `${leftPct}%`,
                      width: `${widthPct}%`,
                      top: 5,
                      bottom: 5,
                      border: '1px dashed #fcd34d',
                      background: 'rgba(245, 158, 11, 0.14)',
                      borderRadius: 5,
                    }}
                  />
                );
              })}

              {/* Defect pins */}
              {laneDefects.map((d) => (
                <div
                  key={d.id}
                  title={`${d.id} (${d.source_dept}, Sev ${d.severity}, Group ${d.asset_criticality}) @ ${d.km_post} km · Score ${d.stage_a?.score ?? '-'}`}
                  style={{
                    position: 'absolute',
                    left: `${toPct(d.km_post)}%`,
                    top: '50%',
                    transform: 'translate(-50%, -50%)',
                    width: 11,
                    height: 11,
                    borderRadius: '50%',
                    background: DEPT_COLOR[d.source_dept] || '#e6eefc',
                    border: '2px solid #0b1120',
                    cursor: 'help',
                  }}
                />
              ))}
            </div>
          </div>
        );
      })}

      {/* Station ticks */}
      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10 }} className="muted mono">
        {stations.map((st) => (
          <span key={st}>{st}</span>
        ))}
      </div>
    </div>
  );
}
