/**
 * Safe transcript & commerce review formatting utilities.
 */
import { escapeHtml } from './api.js';

export function commerceStatusLabel(status) {
  return {
    suspected: '疑似带货',
    no_signal: '未见带货',
    uncertain: '需人工复核',
    error: '识别失败',
  }[status] || '未识别';
}

export function renderEvidenceList(evidence = []) {
  if (!Array.isArray(evidence) || !evidence.length) return '';
  return evidence.map(ev => {
    const quote = escapeHtml(ev.quote || '');
    const kind = escapeHtml(ev.kind || '');
    const reason = escapeHtml(ev.reason || '');
    return `<li class="evidence-item">${kind ? `<span class="badge">${kind}</span>` : ''}<blockquote>${quote}</blockquote>${reason ? `<small>${reason}</small>` : ''}</li>`;
  }).join('');
}
