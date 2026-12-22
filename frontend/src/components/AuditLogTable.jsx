import React from 'react';

function fmtMin(m) {
  return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(Math.round(m % 60)).padStart(2, '0')}`;
}

export default function AuditLogTable({ entries = [] }) {
  if (entries.length === 0) {
    return (
      <div className="empty-state">
        No human review decisions recorded yet. Approve, modify, or reject a pending plan to append
        an immutable audit log row.
      </div>
    );
  }

  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Time (UTC)</th>
            <th>Block / Line</th>
            <th>Window</th>
            <th>Decision</th>
            <th>Actor</th>
            <th>Reason Code</th>
            <th>Solver</th>
            <th>Notes</th>
          </tr>
        </thead>
        <tbody>
          {entries.map((entry) => (
            <tr key={entry.id}>
              <td className="mono muted">{entry.decided_at?.slice(0, 19).replace('T', ' ')}</td>
              <td className="mono">
                {entry.shadow_block_id}{' '}
                <span className="muted">({entry.line_direction})</span>
              </td>
              <td className="mono">
                {fmtMin(entry.start_min)}–{fmtMin(entry.end_min)}
              </td>
              <td>
                <span
                  className={`badge ${
                    entry.decision === 'APPROVED'
                      ? 'badge-verified'
                      : entry.decision === 'REJECTED'
                        ? 'badge-bad'
                        : 'badge-ok'
                  }`}
                >
                  {entry.decision}
                </span>
              </td>
              <td>{entry.actor}</td>
              <td className="mono">{entry.reason_code}</td>
              <td className="mono muted">{entry.solver_used}</td>
              <td className="muted">{entry.notes || '—'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
