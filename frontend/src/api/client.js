// Live fetch() + polling API client for Path-Setu FastAPI backend.
// Uses Vite dev proxy `/api` by default (configurable via VITE_API_BASE_URL).

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '/api').replace(/\/$/, '');

async function request(path, options = {}) {
  const url = `${API_BASE_URL}${path}`;
  const isFormData = options.body instanceof FormData;
  const headers = {
    ...(isFormData ? {} : options.body ? { 'Content-Type': 'application/json' } : {}),
    ...(options.headers || {}),
  };

  const response = await fetch(url, { ...options, headers });
  let payload = null;
  const contentType = response.headers.get('content-type') || '';
  if (contentType.includes('application/json')) {
    payload = await response.json();
  } else {
    payload = await response.text();
  }

  if (!response.ok) {
    const detail =
      payload && typeof payload === 'object' && payload.detail
        ? payload.detail
        : typeof payload === 'string' && payload
          ? payload
          : `HTTP ${response.status}`;
    const err = new Error(detail);
    err.status = response.status;
    err.payload = payload;
    throw err;
  }

  return payload;
}

export const api = {
  baseUrl: API_BASE_URL,

  getHealth: () => request('/health'),

  getCorridorState: (lineDirection) => {
    const q = lineDirection && lineDirection !== 'ALL' ? `?line_direction=${lineDirection}` : '';
    return request(`/corridor-state${q}`);
  },

  loadSampleFixtures: () => request('/fixtures/load-sample', { method: 'POST' }),

  ingestDefectsJson: (records) =>
    request('/ingest/defects', { method: 'POST', body: JSON.stringify(records) }),

  ingestDefectsCsv: (file) => {
    const form = new FormData();
    form.append('file', file);
    return request('/ingest/defects', { method: 'POST', body: form });
  },

  ingestTimetableJson: (records) =>
    request('/ingest/timetable', { method: 'POST', body: JSON.stringify(records) }),

  ingestTimetableCsv: (file) => {
    const form = new FormData();
    form.append('file', file);
    return request('/ingest/timetable', { method: 'POST', body: form });
  },

  scoreDefects: (payload = {}) =>
    request('/score', { method: 'POST', body: JSON.stringify(payload) }),

  clusterDefects: (payload = {}) =>
    request('/cluster', { method: 'POST', body: JSON.stringify(payload) }),

  optimizeSchedule: (payload = {}) =>
    request('/optimize', { method: 'POST', body: JSON.stringify(payload) }),

  getPendingPlans: (lineDirection) => {
    const q = lineDirection && lineDirection !== 'ALL' ? `?line_direction=${lineDirection}` : '';
    return request(`/plans/pending-review${q}`);
  },

  submitPlanDecision: (planId, decisionPayload) =>
    request(`/plans/${encodeURIComponent(planId)}/decision`, {
      method: 'POST',
      body: JSON.stringify(decisionPayload),
    }),

  getAuditLog: () => request('/audit-log'),

  injectDelay: (payload) =>
    request('/simulate/inject-delay', { method: 'POST', body: JSON.stringify(payload) }),

  runStrategicHorizon: (payload = { weeks: 26 }) =>
    request('/strategic/horizon', { method: 'POST', body: JSON.stringify(payload) }),
};

/**
 * Polling helper returning a cleanup function to stop the interval.
 */
export function startPolling(callback, intervalMs = 5000) {
  let cancelled = false;
  let timer = null;

  const tick = async () => {
    if (cancelled) return;
    try {
      await callback();
    } catch {
      // Caller handles error state inside callback.
    }
    if (!cancelled) {
      timer = setTimeout(tick, intervalMs);
    }
  };

  tick();
  return () => {
    cancelled = true;
    if (timer) clearTimeout(timer);
  };
}

export { API_BASE_URL };
