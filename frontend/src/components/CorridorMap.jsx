import React from 'react';

const DEPT_INFO = {
  TMS: { label: 'Track (TMS)', color: '#0369a1' },
  SMMS: { label: 'Signals (SMMS)', color: '#15803d' },
  TDMS: { label: 'Power (TDMS)', color: '#b45309' },
};

const BLOCK_STYLE = {
  APPROVED: { fill: '#dcfce7', stroke: '#15803d', text: '#14532d' },
  MODIFIED: { fill: '#e0f2fe', stroke: '#0369a1', text: '#0c4a6e' },
  REJECTED: { fill: '#fee2e2', stroke: '#b91c1c', text: '#7f1d1d' },
};

export default function CorridorMap({
  defects = [],
  shadowBlocks = [],
  stations = ['KVZ', 'TTU', 'BTTR', 'SKM', 'NLR'],
}) {
  if (defects.length === 0) {
    return (
      <div className="empty-state">
        <div className="empty-title">No track issues loaded</div>
        <div>Generate a safe plan on the Schedule tab to plot issues along the corridor.</div>
      </div>
    );
  }

  const kmValues = defects.map((d) => Number(d.km_post));
  const minKm = Math.floor(Math.min(...kmValues, 174) - 2);
  const maxKm = Math.ceil(Math.max(...kmValues, 224) + 2);
  const span = Math.max(1, maxKm - minKm);

  const X_START = 56;
  const X_END = 696;
  const toX = (km) => X_START + ((Number(km) - minKm) / span) * (X_END - X_START);

  const stationTicks = stations.map((code, idx) => {
    const ratio = stations.length > 1 ? idx / (stations.length - 1) : 0;
    const x = X_START + ratio * (X_END - X_START);
    const approxKm = (minKm + ratio * span).toFixed(0);
    return { code, x, approxKm };
  });

  const upY = 56;
  const dnY = 122;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div className="legend">
        {Object.entries(DEPT_INFO).map(([key, info]) => (
          <span key={key} className="legend-item">
            <span
              style={{
                width: 10,
                height: 10,
                borderRadius: '9999px',
                background: info.color,
                display: 'inline-block',
              }}
            />
            {info.label}
          </span>
        ))}
      </div>

      <svg
        viewBox="0 0 740 190"
        className="corridor-svg"
        role="img"
        aria-label="Kavali to Nellore double-line track map"
      >
        {stationTicks.map((st) => (
          <line
            key={`guide-${st.code}`}
            x1={st.x}
            y1={22}
            x2={st.x}
            y2={150}
            stroke="#d0d6d1"
            strokeDasharray="4 4"
            strokeWidth="1"
          />
        ))}

        {/* UP TRACK */}
        <text
          x="10"
          y={upY + 4}
          fill="#012d1d"
          fontFamily="Commissioner, sans-serif"
          fontSize="12"
          fontWeight="700"
        >
          UP
        </text>
        <line x1={X_START} y1={upY} x2={X_END} y2={upY} stroke="#1b4332" strokeWidth="4" />

        {/* DN TRACK */}
        <text
          x="10"
          y={dnY + 4}
          fill="#ac3400"
          fontFamily="Commissioner, sans-serif"
          fontSize="12"
          fontWeight="700"
        >
          DN
        </text>
        <line x1={X_START} y1={dnY} x2={X_END} y2={dnY} stroke="#525954" strokeWidth="4" />

        {/* Grouped work zones */}
        {shadowBlocks.map((b, idx) => {
          const yCenter = b.line_direction === 'UP' ? upY : dnY;
          const x1 = toX(b.km_start);
          const x2 = toX(b.km_end);
          const width = Math.max(26, x2 - x1);
          const rectX = x2 - x1 < 26 ? x1 - (26 - (x2 - x1)) / 2 : x1;
          const st = BLOCK_STYLE[b.status] || {
            fill: '#fef3c7',
            stroke: '#b45309',
            text: '#78350f',
          };
          const above = idx % 2 === 0;
          return (
            <g key={b.id}>
              <title>
                {`${b.id} (${b.km_start}–${b.km_end} km) · Issues: ${(b.task_ids || []).join(', ')}`}
              </title>
              <rect
                x={rectX}
                y={yCenter - 13}
                width={width}
                height={26}
                rx={4}
                fill={st.fill}
                fillOpacity="0.8"
                stroke={st.stroke}
                strokeWidth="1.5"
                strokeDasharray="4 2"
              />
              <text
                x={rectX + width / 2}
                y={above ? yCenter - 19 : yCenter + 26}
                textAnchor="middle"
                fill={st.text}
                fontFamily="Source Code Pro, monospace"
                fontSize="9.5"
                fontWeight="600"
              >
                {b.id.replace('SB-', '')}
              </text>
            </g>
          );
        })}

        {/* Defect pins */}
        {defects.map((d) => {
          const cx = toX(d.km_post);
          const cy = d.line_direction === 'UP' ? upY : dnY;
          const fill = DEPT_INFO[d.source_dept]?.color || '#1b1c19';
          return (
            <g key={d.id} style={{ cursor: 'help' }}>
              <title>
                {`${d.id} · ${DEPT_INFO[d.source_dept]?.label || d.source_dept} · km ${d.km_post} · Risk ${d.stage_a?.score ?? '-'}/100`}
              </title>
              <circle cx={cx} cy={cy} r={6} fill={fill} stroke="#ffffff" strokeWidth="2" />
            </g>
          );
        })}

        {/* Station markers */}
        {stationTicks.map((st) => (
          <g key={st.code} textAnchor="middle" fill="#1b1c19">
            <circle cx={st.x} cy={upY} r="4" fill="#1b1c19" />
            <circle cx={st.x} cy={dnY} r="4" fill="#1b1c19" />
            <text
              x={st.x}
              y={168}
              fontFamily="Hubot Sans, sans-serif"
              fontSize="12"
              fontWeight="700"
            >
              {st.code}
            </text>
            <text
              x={st.x}
              y={182}
              fontFamily="Source Code Pro, monospace"
              fontSize="10"
              fill="#525954"
            >
              km {st.approxKm}
            </text>
          </g>
        ))}
      </svg>
    </div>
  );
}
