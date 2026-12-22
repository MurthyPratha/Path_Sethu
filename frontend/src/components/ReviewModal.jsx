import React, { useEffect, useState } from 'react';

const DEFAULT_REASON_BY_DECISION = {
  APPROVED: 'WINDOW_CLEAR_VERIFIED',
  MODIFIED: 'OPERATIONAL_SHIFT',
  REJECTED: 'SAFETY_OR_RESOURCE_CONFLICT',
};

export default function ReviewModal({ plan, onClose, onSubmit, submitting }) {
  const [actor, setActor] = useState('Sr.DEN/GTL');
  const [decision, setDecision] = useState('APPROVED');
  const [reasonCode, setReasonCode] = useState(DEFAULT_REASON_BY_DECISION.APPROVED);
  const [reasonTouched, setReasonTouched] = useState(false);
  const [notes, setNotes] = useState('');
  const [newStart, setNewStart] = useState(plan ? plan.start_min : 0);
  const [newEnd, setNewEnd] = useState(plan ? plan.end_min : 120);
  const [localError, setLocalError] = useState('');

  useEffect(() => {
    if (plan) {
      setDecision('APPROVED');
      setReasonCode(DEFAULT_REASON_BY_DECISION.APPROVED);
      setReasonTouched(false);
      setNotes('');
      setNewStart(plan.start_min);
      setNewEnd(plan.end_min);
      setLocalError('');
    }
  }, [plan]);

  if (!plan) return null;

  const handleSubmit = async (e) => {
    e.preventDefault();
    setLocalError('');
    if (!actor.trim() || !reasonCode.trim()) {
      setLocalError('Actor and Reason Code are required.');
      return;
    }

    const payload = {
      actor: actor.trim(),
      decision,
      reason_code: reasonCode.trim(),
      notes: notes.trim(),
    };
    if (decision === 'MODIFIED') {
      payload.new_start_min = Number(newStart);
      payload.new_end_min = Number(newEnd);
    }

    try {
      await onSubmit(plan.id, payload);
    } catch (err) {
      setLocalError(err.message || 'Failed to record decision.');
    }
  };

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true">
      <div className="modal">
        <div className="card-header">
          <h3 className="card-title">Human-in-the-Loop Review — {plan.shadow_block_id}</h3>
          <button type="button" className="btn" onClick={onClose}>
            Close
          </button>
        </div>

        <div className="muted mono" style={{ marginBottom: 12 }}>
          Plan {plan.id} · {plan.line_direction} · Current [{plan.start_min}, {plan.end_min}] min
        </div>

        {localError && <div className="banner-error">{localError}</div>}

        <form onSubmit={handleSubmit}>
          <div className="form-field">
            <label htmlFor="review-actor">Reviewer / Actor *</label>
            <input
              id="review-actor"
              className="input"
              value={actor}
              onChange={(e) => setActor(e.target.value)}
              required
            />
          </div>

          <div className="form-row-2">
            <div className="form-field">
              <label htmlFor="review-decision">Decision *</label>
              <select
                id="review-decision"
                className="select"
                value={decision}
                onChange={(e) => {
                  const next = e.target.value;
                  setDecision(next);
                  if (!reasonTouched) {
                    setReasonCode(DEFAULT_REASON_BY_DECISION[next] || '');
                  }
                }}
              >
                <option value="APPROVED">APPROVED</option>
                <option value="MODIFIED">MODIFIED</option>
                <option value="REJECTED">REJECTED</option>
              </select>
            </div>
            <div className="form-field">
              <label htmlFor="review-reason">Reason Code *</label>
              <input
                id="review-reason"
                className="input"
                value={reasonCode}
                onChange={(e) => {
                  setReasonCode(e.target.value);
                  setReasonTouched(true);
                }}
                required
              />
            </div>
          </div>

          {decision === 'MODIFIED' && (
            <div className="form-row-2">
              <div className="form-field">
                <label htmlFor="review-start">New Start Min (0–1440)</label>
                <input
                  id="review-start"
                  type="number"
                  min="0"
                  max="1440"
                  className="input"
                  value={newStart}
                  onChange={(e) => setNewStart(e.target.value)}
                  required
                />
              </div>
              <div className="form-field">
                <label htmlFor="review-end">New End Min (0–1440)</label>
                <input
                  id="review-end"
                  type="number"
                  min="0"
                  max="1440"
                  className="input"
                  value={newEnd}
                  onChange={(e) => setNewEnd(e.target.value)}
                  required
                />
              </div>
            </div>
          )}

          <div className="form-field">
            <label htmlFor="review-notes">Notes (optional)</label>
            <textarea
              id="review-notes"
              className="input"
              rows={2}
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="Document operational rationale for immutable audit log"
            />
          </div>

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 12 }}>
            <button type="button" className="btn" onClick={onClose}>
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting}
              className={`btn ${
                decision === 'APPROVED'
                  ? 'btn-success'
                  : decision === 'REJECTED'
                    ? 'btn-danger'
                    : 'btn-primary'
              }`}
            >
              {submitting ? 'Submitting...' : `Confirm ${decision}`}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
