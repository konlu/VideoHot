/**
 * First-run Environment Health Check & One-Click Auto-Setup Wizard (/api/health, /api/setup/*).
 * Renders a 6-point diagnostic card at the top of Settings with 1-click dependency installation
 * for open-source users, plus a compact onboarding banner when the library is empty.
 */
import { escapeHtml, fetchHealth, apiRequest } from './api.js';

const ACTION_TARGET = {
  llm: { selector: '#key', label: '填写 API Key' },
  douyin: { selector: '#cookie', label: '粘贴 Cookie' },
  channels: { selector: '#wxApi', label: '检查连接' },
  vault: { selector: '#vaultPath', label: '修改路径' },
};

const INSTALL_ACTION = {
  ffmpeg: { label: '一键安装 FFmpeg' },
  asr: { label: '一键安装本地 ASR' },
  douyin: { label: '一键装 F2 环境' },
  vault: { label: '自动创建目录' },
};

const STATUS_LABEL = {
  ok: '就绪',
  warn: '可选 / 待配置',
  error: '缺失',
};

function focusTarget(selector) {
  const el = document.querySelector(selector);
  if (!el) return;
  el.scrollIntoView({ behavior: 'smooth', block: 'center' });
  el.focus({ preventScroll: true });
}

function renderItem(item) {
  const status = ['ok', 'warn', 'error'].includes(item.status) ? item.status : 'warn';
  const needsInstall = status !== 'ok' && (
    item.key === 'ffmpeg' ||
    item.key === 'asr' ||
    item.key === 'vault' ||
    (item.key === 'douyin' && item.has_runtime === false)
  );
  const installBtn = needsInstall && INSTALL_ACTION[item.key]
    ? `<button type="button" class="primary sm health-install" data-install-target="${escapeHtml(item.key)}">${escapeHtml(INSTALL_ACTION[item.key].label)}</button>`
    : '';
  const target = !installBtn && status !== 'ok' ? ACTION_TARGET[item.key] : null;
  const jumpBtn = target
    ? `<button type="button" class="ghost sm health-jump" data-jump="${escapeHtml(target.selector)}">${escapeHtml(target.label)}</button>`
    : '';

  return `
    <li class="health-item health-${status}" data-health-key="${escapeHtml(item.key)}">
      <span class="health-dot" aria-hidden="true"></span>
      <div class="health-copy">
        <div class="health-row">
          <strong>${escapeHtml(item.label)}</strong>
          <span class="health-pill">${STATUS_LABEL[status]}</span>
        </div>
        <div class="health-summary">${escapeHtml(item.summary)}</div>
        ${item.hint ? `<small class="health-hint">${escapeHtml(item.hint)}</small>` : ''}
      </div>
      ${installBtn || jumpBtn}
    </li>`;
}

export async function mountSettingsHealth(settingsEl) {
  if (!settingsEl) return;
  let panel = settingsEl.querySelector('#healthPanel');
  if (!panel) {
    panel = document.createElement('section');
    panel.id = 'healthPanel';
    panel.className = 'health-panel';
    settingsEl.prepend(panel);
  }
  panel.innerHTML = `
    <div class="health-head">
      <div>
        <h2>环境与依赖体检</h2>
        <small id="healthMeta">正在检查 FFmpeg、本地 ASR、采集插件与模型配置…</small>
      </div>
      <div class="health-head-actions">
        <button type="button" class="ghost sm" id="healthAutoSetupBtn" title="自动检测并安装缺失的 FFmpeg、本地 ASR、抖音 F2 与知识库目录">一键配置环境</button>
        <button type="button" class="ghost sm" id="healthRefreshBtn">重新检测</button>
      </div>
    </div>
    <ul class="health-list" id="healthList"></ul>
    <div class="health-setup-log hidden" id="healthSetupLog" aria-live="polite">
      <div class="health-setup-log-head">
        <strong id="healthSetupStatus">正在配置环境…</strong>
        <small>开源用户也可在项目根目录运行 <code>python setup_env.py</code></small>
      </div>
      <pre id="healthSetupOutput"></pre>
    </div>`;

  let pollTimer = null;

  const stopSetupPoll = () => {
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
  };

  const pollSetup = async () => {
    stopSetupPoll();
    if (!panel.isConnected) return;
    try {
      const st = await apiRequest('setup/status', 'GET');
      const box = panel.querySelector('#healthSetupLog');
      const title = panel.querySelector('#healthSetupStatus');
      const pre = panel.querySelector('#healthSetupOutput');
      const autoBtn = panel.querySelector('#healthAutoSetupBtn');
      if (box && (st.running || (st.logs && st.logs.length))) {
        box.classList.remove('hidden');
        if (title) {
          title.textContent = st.running
            ? `正在自动配置：${st.current || '准备中'}…`
            : '一键环境配置执行完毕（已自动刷新检测结果）';
        }
        if (pre) {
          pre.textContent = (st.logs || []).join('\n');
          pre.scrollTop = pre.scrollHeight;
        }
      }
      if (autoBtn) autoBtn.disabled = !!st.running;
      if (st.running) {
        pollTimer = setTimeout(pollSetup, 1200);
      } else if (st.finished_at) {
        await load();
      }
    } catch {}
  };

  const triggerSetup = async (targets) => {
    const autoBtn = panel.querySelector('#healthAutoSetupBtn');
    const box = panel.querySelector('#healthSetupLog');
    const title = panel.querySelector('#healthSetupStatus');
    const pre = panel.querySelector('#healthSetupOutput');
    if (autoBtn) autoBtn.disabled = true;
    if (box) box.classList.remove('hidden');
    if (title) title.textContent = '正在启动自动配置…';
    if (pre) pre.textContent = '';
    try {
      await apiRequest('setup/run', 'POST', { targets });
      pollSetup();
    } catch (err) {
      if (title) title.textContent = '启动失败：' + (err?.message || '请稍后重试');
      if (autoBtn) autoBtn.disabled = false;
    }
  };

  const load = async () => {
    const btn = panel.querySelector('#healthRefreshBtn');
    const autoBtn = panel.querySelector('#healthAutoSetupBtn');
    const meta = panel.querySelector('#healthMeta');
    const list = panel.querySelector('#healthList');
    if (btn) btn.disabled = true;
    try {
      const data = await fetchHealth();
      if (!panel.isConnected) return;
      const items = Array.isArray(data.items) ? data.items : [];
      const errors = items.filter(it => it.status === 'error').length;
      const autoTargets = items
        .filter(it => it.status !== 'ok' && (
          it.key === 'ffmpeg' || it.key === 'asr' || it.key === 'vault' ||
          (it.key === 'douyin' && it.has_runtime === false)
        ))
        .map(it => it.key);
      meta.textContent = errors
        ? `已就绪 ${data.ready_count} / ${data.total_count} 项 · 发现 ${errors} 项必需依赖缺失，可点击右侧「一键配置环境」自动补齐`
        : `已就绪 ${data.ready_count} / ${data.total_count} 项 · 核心环境运行正常`;
      if (autoBtn) {
        autoBtn.classList.toggle('primary', autoTargets.length > 0);
        autoBtn.classList.toggle('ghost', autoTargets.length === 0);
        autoBtn.textContent = autoTargets.length ? `一键补齐缺失项 (${autoTargets.length})` : '一键检测 / 补齐环境';
        autoBtn.onclick = () => triggerSetup(autoTargets.length ? autoTargets : ['all']);
      }
      list.innerHTML = items.map(renderItem).join('');
      list.querySelectorAll('[data-jump]').forEach(b => {
        b.addEventListener('click', () => focusTarget(b.dataset.jump));
      });
      list.querySelectorAll('[data-install-target]').forEach(b => {
        b.addEventListener('click', () => triggerSetup([b.dataset.installTarget]));
      });
    } catch (err) {
      if (meta) meta.textContent = '体检接口暂不可用：' + (err?.message || '请稍后重试');
    } finally {
      if (btn) btn.disabled = false;
    }
  };

  panel.querySelector('#healthRefreshBtn')?.addEventListener('click', load);
  await load();
  // Check if a background setup is currently active
  try {
    const st = await apiRequest('setup/status', 'GET');
    if (st.running) pollSetup();
  } catch {}
}

export function mountEmptyOverviewBanner(mainEl, openSettings) {
  if (!mainEl || mainEl.querySelector('#overviewHealthHint')) return;
  const emptyBox = mainEl.querySelector('.empty');
  if (!emptyBox) return;
  const banner = document.createElement('div');
  banner.id = 'overviewHealthHint';
  banner.className = 'overview-health-banner';
  banner.innerHTML = `
    <span>首次使用？先运行一键环境体检与自动配置，确认 FFmpeg、本地离线转写与平台连接就绪。</span>
    <button type="button" class="ghost sm" data-open-health>打开一键配置</button>`;
  banner.querySelector('[data-open-health]')?.addEventListener('click', () => {
    if (typeof openSettings === 'function') openSettings();
  });
  emptyBox.before(banner);
}
