import React from 'react';

function fmtMin(m) {
  return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(Math.round(m % 60)).padStart(2, '0')}`;
}

const DECISION_META = {
  APPROVED: { cls: 'badge badge-safe', label: 'Approved' },
  MODIFIED: { cls: 'badge badge-info', label: 'Edited' },
  REJECTED: { cls: 'badge badge-danger', label: 'Rejected' },
};

export default function AuditLogTable({ entries = [] }) {
  if (entries.length === 0) {
    return (
      <div className="empty-state">
        <div className="empty-title">No decisions recorded yet</div>
        <div>
          Approve, edit, or reject a maintenance block on the Schedule tab and it will appear here
          permanently.
        </div>
      </div>
    );
  }

  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>When (UTC)</th>
            <th>Block</th>
            <th>Time Window</th>
            <th>Decision</th>
            <th>Reviewed By</th>
            <th>Reason</th>
            <th>Notes</th>
          </tr>
        </thead>
        <tbody>
          {entries.map((entry) => {
            const meta = DECISION_META[entry.decision] || {
              cls: 'badge badge-neutral',
              label: entry.decision,
            };
            return (
              <tr key={entry.id}>
                <td className="mono muted">{entry.decided_at?.slice(0, 16).replace('T', ' ')}</td>
                <td className="mono" style={{ fontWeight: 600 }}>
                  {entry.shadow_block_id}{' '}
                  <span className="muted">({entry.line_direction})</span>
                </td>
                <td className="mono">
                  {fmtMin(entry.start_min)} – {fmtMin(entry.end_min)}
                </td>
                <td>
                  <span className={meta.cls}>{meta.label}</span>
                </td>
                <td style={{ fontWeight: 500 }}>{entry.actor}</td>
                <td className="muted" style={{ fontSize: 12 }}>
                  {entry.reason_code?.replaceAll('_', ' ')}
                </td>
                <td className="muted">{entry.notes || '—'}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
