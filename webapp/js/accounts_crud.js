/**
 * Account CRUD & batch management helpers.
 */
import { batchAccountsApi } from './api.js';

export function filterAccountsByQuery(accounts, query) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return accounts;
  return accounts.filter(a => {
    const name = String(a.name || '').toLowerCase();
    const cat = String(a.category || '').toLowerCase();
    const platform = a.platform === 'douyin' ? '抖音 douyin' : '视频号 channels';
    return name.includes(q) || cat.includes(q) || platform.includes(q);
  });
}

export async function runBatchCategorize(ids, category) {
  return batchAccountsApi('categorize', ids, { category });
}

export async function runBatchDelete(ids) {
  return batchAccountsApi('delete', ids);
}
