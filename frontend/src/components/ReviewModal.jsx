import React, { useEffect, useState } from 'react';
import { CloseIcon } from './Icons.jsx';

function minToTime(m) {
  const n = Math.max(0, Math.min(1439, Math.round(Number(m) || 0)));
  return `${String(Math.floor(n / 60)).padStart(2, '0')}:${String(n % 60).padStart(2, '0')}`;
}

function timeToMin(hhmm) {
  const [h, m] = String(hhmm || '00:00').split(':').map(Number);
  if (!Number.isFinite(h) || !Number.isFinite(m)) return null;
  return h * 60 + m;
}

function riskInfo(score) {
  const val = Number(score ?? 0);
  if (val >= 70) return { label: 'High', color: 'var(--danger)' };
  if (val >= 45) return { label: 'Medium', color: 'var(--warn)' };
  return { label: 'Low', color: 'var(--safe)' };
}

const FACTOR_LABELS = [
  { key: 'severity', label: 'Severity' },
  { key: 'gmt', label: 'Traffic' },
  { key: 'age', label: 'Age' },
  { key: 'tsr', label: 'Speed Lim' },
  { key: 'criticality', label: 'Class' },
];

export default function ReviewModal({ plan, onClose, onSubmit, submitting }) {
  const [actor, setActor] = useState('Sr.DEN/GTL');
  const [startTime, setStartTime] = useState('00:00');
  const [endTime, setEndTime] = useState('01:30');
  const [reasonCode, setReasonCode] = useState('WINDOW_CLEAR_VERIFIED');
  const [notes, setNotes] = useState('');
  const [showBreakdown, setShowBreakdown] = useState(false);
  const [localError, setLocalError] = useState('');

  useEffect(() => {
    if (plan) {
      setStartTime(minToTime(plan.start_min));
      setEndTime(minToTime(plan.end_min));
      setReasonCode('WINDOW_CLEAR_VERIFIED');
      setNotes('');
      setShowBreakdown(false);
      setLocalError('');
    }
  }, [plan]);

  if (!plan) return null;

  const primary = (plan.tasks || [])[0];
  const score = primary?.score;
  const risk = score !== undefined ? riskInfo(score) : null;
  const stageB = primary?.stage_b;
  const origStart = minToTime(plan.start_min);
  const origEnd = minToTime(plan.end_min);
  const timeChanged = startTime !== origStart || endTime !== origEnd;
  const isPending = plan.status === 'PENDING_REVIEW';

  const submitAction = async (mode) => {
    setLocalError('');
    if (!actor.trim()) {
      setLocalError('Please enter your name or role.');
      return;
    }

    let decision = mode;
    const payload = {
      actor: actor.trim(),
      reason_code: reasonCode,
      notes: notes.trim(),
    };

    if (mode === 'APPROVE_OR_SAVE') {
      if (timeChanged) {
        const sMin = timeToMin(startTime);
        const eMin = timeToMin(endTime);
        if (sMin === null || eMin === null || eMin <= sMin) {
          setLocalError('End time must be after start time.');
          return;
        }
        decision = 'MODIFIED';
        payload.new_start_min = sMin;
        payload.new_end_min = eMin;
        if (reasonCode === 'WINDOW_CLEAR_VERIFIED') {
          payload.reason_code = 'ADJACENT_TRAIN_MARGIN';
        }
      } else {
        decision = 'APPROVED';
      }
    } else if (mode === 'REJECTED') {
      payload.reason_code =
        reasonCode === 'WINDOW_CLEAR_VERIFIED' ? 'OHE_CREW_UNAVAILABLE' : reasonCode;
    }

    payload.decision = decision;

    try {
      await onSubmit(plan.id, payload);
    } catch (err) {
      setLocalError(err.message || 'Could not save decision.');
    }
  };

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="inspect-title">
      <div className="modal">
        <div className="card-head" style={{ borderBottom: '1px solid var(--border)', paddingBottom: 12 }}>
          <div>
            <h2 id="inspect-title" className="card-title" style={{ fontSize: 18 }}>
              Block {plan.shadow_block_id} · {plan.line_direction} Track
            </h2>
            <p className="card-sub mono">
              {origStart} – {origEnd} · km {plan.km_start}
              {plan.km_end !== plan.km_start ? `–${plan.km_end}` : ''}
            </p>
          </div>
          <button type="button" className="btn btn-icon" aria-label="Close" onClick={onClose}>
            <CloseIcon size={16} />
          </button>
        </div>

        <div className="modal-summary">
          <div>
            <div className="modal-kicker">Risk Score</div>
            <div className="modal-stat" style={{ color: risk?.color || 'var(--text)' }}>
              {risk ? `${risk.label} · ${score}/100` : 'No score yet'}
            </div>
          </div>
          <div>
            <div className="modal-kicker">AI Failure Chance</div>
            <div className="modal-stat" style={{ color: 'var(--accent)' }}>
              {stageB?.status === 'OK'
                ? `${Math.round(stageB.failure_prob * 100)}%`
                : 'Not available'}
            </div>
          </div>
        </div>

        {primary?.breakdown && (
          <div>
            <button
              type="button"
              className="text-link-btn"
              onClick={() => setShowBreakdown((v) => !v)}
            >
              {showBreakdown ? 'Hide score breakdown' : 'See why it got this risk score'}
            </button>
            {showBreakdown && (
              <div className="breakdown-grid">
                {FACTOR_LABELS.map(({ key, label }) => (
                  <div key={key} className="breakdown-cell">
                    <div className="muted">{label}</div>
                    <div className="mono" style={{ fontWeight: 700, fontSize: 12 }}>
                      {primary.breakdown[key] ?? 0}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {(plan.task_ids || []).length > 0 && (
          <div style={{ fontSize: 13 }}>
            <span className="muted" style={{ fontWeight: 600 }}>
              Included issues:{' '}
            </span>
            <span className="mono">{plan.task_ids.join(', ')}</span>
          </div>
        )}

        {localError && <div className="banner error">{localError}</div>}

        {isPending ? (
          <>
            <div className="form-grid-2">
              <div className="form-field">
                <label className="form-label" htmlFor="edit-start">
                  Start Time
                </label>
                <input
                  id="edit-start"
                  type="time"
                  className="input mono"
                  value={startTime}
                  onChange={(e) => setStartTime(e.target.value)}
                />
              </div>
              <div className="form-field">
                <label className="form-label" htmlFor="edit-end">
                  End Time
                </label>
                <input
                  id="edit-end"
                  type="time"
                  className="input mono"
                  value={endTime}
                  onChange={(e) => setEndTime(e.target.value)}
                />
              </div>
            </div>

            <div className="form-grid-2">
              <div className="form-field">
                <label className="form-label" htmlFor="edit-actor">
                  Your Name / Role
                </label>
                <input
                  id="edit-actor"
                  className="input"
                  value={actor}
                  onChange={(e) => setActor(e.target.value)}
                />
              </div>
              <div className="form-field">
                <label className="form-label" htmlFor="edit-reason">
                  Reason
                </label>
                <select
                  id="edit-reason"
                  className="select"
                  value={reasonCode}
                  onChange={(e) => setReasonCode(e.target.value)}
                >
                  <option value="WINDOW_CLEAR_VERIFIED">Window clear &amp; safe</option>
                  <option value="ADJACENT_TRAIN_MARGIN">Adjusted for extra safety gap</option>
                  <option value="OHE_CREW_UNAVAILABLE">Crew not available</option>
                  <option value="SAFETY_OR_RESOURCE_CONFLICT">Safety or resource conflict</option>
                </select>
              </div>
            </div>

            <div className="form-field">
              <label className="form-label" htmlFor="edit-notes">
                Notes (optional)
              </label>
              <textarea
                id="edit-notes"
                className="textarea"
                rows={2}
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="Add a short note for the history log..."
              />
            </div>

            <div className="modal-footer">
              <button
                type="button"
                className="btn btn-danger-outline"
                disabled={submitting}
                onClick={() => submitAction('REJECTED')}
              >
                Reject
              </button>
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" className="btn" onClick={onClose}>
                  Cancel
                </button>
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={submitting}
                  onClick={() => submitAction('APPROVE_OR_SAVE')}
                >
                  {submitting ? 'Saving...' : timeChanged ? 'Save Time Change' : 'Approve'}
                </button>
              </div>
            </div>
          </>
        ) : (
          <div className="modal-footer">
            <span className="badge badge-safe">
              Already {plan.status === 'APPROVED' ? 'Approved' : plan.status === 'MODIFIED' ? 'Edited' : plan.status}
            </span>
            <button type="button" className="btn btn-primary" onClick={onClose}>
              Done
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
