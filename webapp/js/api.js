/**
 * Shared zero-build ES module API helpers for video-copy-analyzer.
 */

export function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  }[ch]));
}

export async function apiRequest(path, method = 'GET', body = undefined) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const res = await fetch('/api/' + path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.ok === false) {
    throw new Error(data.error || data.msg || `请求失败 (${res.status})`);
  }
  return data;
}

export function fetchHealth() {
  return apiRequest('health', 'GET');
}

export function cancelJobApi(jid) {
  return apiRequest(`library/jobs/${encodeURIComponent(jid)}/cancel`, 'POST', {});
}

export function resumeJobApi(jid) {
  return apiRequest(`library/jobs/${encodeURIComponent(jid)}/resume`, 'POST', {});
}

export function retryFailedJobApi(jid) {
  return apiRequest(`library/jobs/${encodeURIComponent(jid)}/retry-failed`, 'POST', {});
}

export function clearCompletedJobsApi() {
  return apiRequest('library/jobs/clear-completed', 'POST', {});
}

export function deleteJobApi(jid) {
  return apiRequest(`library/jobs/${encodeURIComponent(jid)}`, 'DELETE');
}

export function batchAccountsApi(action, ids, extra = {}) {
  return apiRequest('library/accounts/batch', 'POST', { action, ids, ...extra });
}
