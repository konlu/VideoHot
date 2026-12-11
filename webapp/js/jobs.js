/**
 * Persistent job queue lifecycle helpers (cancel / resume / retry-failed / clear / delete).
 */
import {
  cancelJobApi,
  clearCompletedJobsApi,
  deleteJobApi,
  resumeJobApi,
  retryFailedJobApi,
} from './api.js';

async function confirmAction(message, opts) {
  if (typeof window.UI?.confirm === 'function') {
    return window.UI.confirm(message, opts);
  }
  return window.confirm(message);
}

export function bindJobActions({ toast, renderJobs, refreshJobStatus }) {
  window.cancelJob = async function cancelJob(jid) {
    try {
      await cancelJobApi(jid);
      toast('已发送取消指令，未开始的条目将停止处理');
      if (typeof renderJobs === 'function') renderJobs();
      if (typeof refreshJobStatus === 'function') refreshJobStatus();
    } catch (e) {
      toast(e.message);
    }
  };

  window.resumeJob = async function resumeJob(jid) {
    try {
      const d = await resumeJobApi(jid);
      toast(`已继续未完成任务（共 ${d.count || ''} 条）`);
      if (typeof renderJobs === 'function') renderJobs();
      if (typeof refreshJobStatus === 'function') refreshJobStatus();
    } catch (e) {
      toast(e.message);
    }
  };

  window.retryFailedJob = async function retryFailedJob(jid) {
    try {
      const d = await retryFailedJobApi(jid);
      toast(`已重新提交失败条目（共 ${d.count || ''} 条）`);
      if (typeof renderJobs === 'function') renderJobs();
      if (typeof refreshJobStatus === 'function') refreshJobStatus();
    } catch (e) {
      toast(e.message);
    }
  };

  window.clearCompletedJobs = async function clearCompletedJobs(count = 0) {
    const label = count > 0 ? `这 ${count} 条已完成的任务记录` : '所有已完成的任务记录';
    const ok = await confirmAction(
      `确定清除${label}？\n\n仅移除任务列表中的记录，已保存的逐字稿、带货识别结果、本地音视频和 Obsidian 笔记都会完整保留。`,
      { title: '清除已完成任务', accept: '确定清除', symbol: 'trash' },
    );
    if (!ok) return;
    try {
      const d = await clearCompletedJobsApi();
      toast(d.count ? `已清除 ${d.count} 条已完成任务` : '没有需要清除的已完成任务');
      if (typeof renderJobs === 'function') renderJobs();
      if (typeof refreshJobStatus === 'function') refreshJobStatus();
    } catch (e) {
      toast(e.message);
    }
  };

  window.deleteJob = async function deleteJob(jid, status = '') {
    if (status && status !== 'done') {
      const ok = await confirmAction(
        '确定移除此未完全结束的任务记录？\n\n移除后将无法通过该卡片一键继续或重试，已保存的逐字稿、识别结果和本地音视频仍会保留。',
        { title: '移除任务记录', accept: '确定移除', symbol: 'trash' },
      );
      if (!ok) return;
    }
    try {
      await deleteJobApi(jid);
      toast('已移除任务记录');
      if (typeof renderJobs === 'function') renderJobs();
      if (typeof refreshJobStatus === 'function') refreshJobStatus();
    } catch (e) {
      toast(e.message);
    }
  };
}
