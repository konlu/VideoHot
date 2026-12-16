/**
 * In-app auto-updater UI: silent startup check, release-notes dialog,
 * live download & SHA256 verification progress, one-click installer launch,
 * sidebar version/update badge, and Settings check-for-updates panel.
 */
import { apiRequest, escapeHtml } from './api.js';

let latestInfo = null;
let latestStatus = null;
let pollTimer = null;
let hasAutoPrompted = false;

function notify(msg) {
  if (typeof window.toast === 'function') window.toast(msg);
}

function fmtBytes(n) {
  const v = Number(n || 0);
  if (!Number.isFinite(v) || v <= 0) return '0 B';
  if (v < 1024) return `${v} B`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
  return `${(v / (1024 * 1024)).toFixed(1)} MB`;
}

function fmtDate(iso) {
  if (!iso) return '';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    return d.toLocaleDateString('zh-CN');
  } catch {
    return '';
  }
}

function modeLabel(mode) {
  if (mode === 'installer') return 'Windows 安装版（支持一键自动升级）';
  if (mode === 'portable') return 'Windows 绿色便携版（校验后自动定位压缩包）';
  if (mode === 'macos') return 'macOS 桌面版（下载后手动替换应用）';
  return '源码开发运行模式';
}

function renderMarkdownNotes(raw) {
  const text = String(raw || '').trim();
  if (!text) return '<p class="update-notes-empty">本次更新包含体验优化与问题修复，详细说明请查看 GitHub 发布页。</p>';
  const lines = text.split(/\r?\n/);
  const blocks = [];
  let inList = false;
  const closeList = () => {
    if (inList) {
      blocks.push('</ul>');
      inList = false;
    }
  };
  const inlineFmt = s => escapeHtml(s)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) {
      closeList();
      continue;
    }
    const h = line.match(/^#{1,4}\s+(.+)$/);
    if (h) {
      closeList();
      blocks.push(`<h4>${inlineFmt(h[1])}</h4>`);
      continue;
    }
    const li = line.match(/^[-*•]\s+(.+)$/);
    if (li) {
      if (!inList) {
        blocks.push('<ul>');
        inList = true;
      }
      blocks.push(`<li>${inlineFmt(li[1])}</li>`);
      continue;
    }
    closeList();
    blocks.push(`<p>${inlineFmt(line)}</p>`);
  }
  closeList();
  return blocks.join('');
}

function syncAsideBadge() {
  const btn = document.getElementById('asideVersionBtn');
  if (!btn) return;
  const ver = latestInfo?.current_version || btn.dataset.version || '';
  const st = latestStatus?.state || 'idle';

  if (st === 'downloading' || st === 'verifying' || st === 'installing') {
    const pct = Number(latestStatus?.progress || 0);
    btn.classList.add('has-update', 'is-busy');
    btn.textContent = st === 'verifying' ? '校验中…' : st === 'installing' ? '安装中…' : `更新 ${pct}%`;
    btn.title = '点击查看更新下载与校验进度';
    return;
  }
  btn.classList.remove('is-busy');

  if (latestInfo?.has_update && latestInfo?.latest_version) {
    btn.classList.add('has-update');
    btn.textContent = `新版本 v${latestInfo.latest_version}`;
    btn.title = `发现新版本 v${latestInfo.latest_version}，点击查看更新详情`;
    return;
  }
  btn.classList.remove('has-update');
  btn.textContent = ver ? `v${ver}` : 'OPEN SOURCE';
  btn.title = '点击检查软件更新';
}

function stopPoll() {
  if (pollTimer) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
}

function renderDialog() {
  const dlg = document.getElementById('updateDialog');
  if (!dlg) return;
  const body = dlg.querySelector('#updateDialogBody');
  if (!body) return;

  const info = latestInfo || {};
  const st = latestStatus || { state: 'idle' };
  const mode = info.install_mode || st.install_mode || 'source';
  const busy = st.state === 'downloading' || st.state === 'verifying' || st.state === 'installing';
  const showProgress = st.state && st.state !== 'idle';
  const pct = Math.max(0, Math.min(100, Number(st.progress || 0)));
  const sizeLabel = info.asset_size ? fmtBytes(info.asset_size) : '';
  const pubDate = fmtDate(info.published_at);

  let primaryLabel = '立即更新';
  let primaryAction = 'download';
  if (mode === 'portable') {
    primaryLabel = '下载并校验便携包';
  } else if (mode === 'macos') {
    primaryLabel = '下载并校验 macOS 版';
  } else if (mode === 'source') {
    primaryLabel = '前往 GitHub 下载';
    primaryAction = 'open';
  }
  if (st.state === 'downloading') primaryLabel = `正在下载 ${pct}%`;
  else if (st.state === 'verifying') primaryLabel = '正在校验 SHA256…';
  else if (st.state === 'installing') primaryLabel = '正在启动安装程序…';
  else if (st.state === 'ready') {
    primaryLabel = mode === 'portable' || mode === 'macos' ? '在文件夹中定位' : '立即安装并重启';
    primaryAction = 'install';
  } else if (st.state === 'error') {
    primaryLabel = '重试更新';
  }

  const speedText = st.state === 'downloading' && st.speed_bps > 0 ? ` · ${fmtBytes(st.speed_bps)}/s` : '';
  const bytesText = st.total_bytes > 0
    ? `${fmtBytes(st.downloaded_bytes)} / ${fmtBytes(st.total_bytes)} · ${pct}%${speedText}`
    : (st.downloaded_bytes > 0 ? `${fmtBytes(st.downloaded_bytes)}${speedText}` : '');

  body.innerHTML = `
    <div class="update-hero">
      <img src="/ui/brand.svg" alt="" class="update-hero-logo">
      <div class="update-hero-copy">
        <div class="update-ver-row">
          <span class="badge">v${escapeHtml(info.current_version || '1.0.0')}</span>
          <span class="update-ver-arrow" aria-hidden="true">→</span>
          <span class="update-ver-new">v${escapeHtml(info.latest_version || '')}</span>
          ${sizeLabel ? `<span class="update-meta-chip">${escapeHtml(sizeLabel)}</span>` : ''}
          ${pubDate ? `<span class="update-meta-chip">${escapeHtml(pubDate)}</span>` : ''}
        </div>
        <p class="update-hero-sub">${escapeHtml(mode === 'installer' ? '将在后台下载安装包、自动核对 SHA256SUMS.txt，完成后自动覆盖升级并保留全部本机数据。' : mode === 'macos' ? '下载并校验后会打开 Finder。请退出 VideoHot，解压后替换原应用。' : mode === 'portable' ? '将下载并校验最新便携版压缩包，完成后在文件管理器中定位。' : '检测到 GitHub Releases 已发布新版本。')}</p>
      </div>
    </div>

    <div class="update-notes-box">
      <div class="update-notes-head">更新内容</div>
      <div class="update-notes-body">${renderMarkdownNotes(info.notes)}</div>
    </div>

    ${showProgress ? `
      <div class="update-progress-card is-${escapeHtml(st.state)}">
        <div class="update-progress-top">
          <span class="update-stage-text">${escapeHtml(st.stage || '')}</span>
          ${st.sha256_verified ? '<span class="update-verified-pill">✓ SHA256 已校验</span>' : ''}
        </div>
        <div class="update-progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}">
          <span class="update-progress-fill" style="width:${pct}%"></span>
        </div>
        ${bytesText ? `<div class="update-progress-meta">${escapeHtml(bytesText)}</div>` : ''}
        ${st.error ? `<div class="update-error-msg" role="alert">${escapeHtml(st.error)}</div>` : ''}
      </div>
    ` : ''}

    <div class="update-dialog-foot">
      <div class="update-foot-left">
        ${!busy && info.latest_version ? `<button type="button" class="ghost sm" id="updateSkipBtn">忽略此版本</button>` : ''}
        ${info.release_url ? `<a class="ghost sm update-ext-link" href="${escapeHtml(info.release_url)}" target="_blank" rel="noopener noreferrer">发布页 ↗</a>` : ''}
      </div>
      <div class="update-foot-right">
        <button type="button" id="updateLaterBtn">${busy ? '后台下载' : '稍后提醒'}</button>
        <button type="button" class="primary" id="updatePrimaryBtn" ${busy ? 'disabled' : ''}>${escapeHtml(primaryLabel)}</button>
      </div>
    </div>
  `;

  body.querySelector('#updateLaterBtn')?.addEventListener('click', () => dlg.close());
  body.querySelector('#updateSkipBtn')?.addEventListener('click', async () => {
    try {
      await apiRequest('app/update/skip', 'POST', { version: info.latest_version || '' });
      if (latestInfo) latestInfo.skipped = true;
      notify(`已忽略 v${info.latest_version}，下次发布更新时再提醒`);
      dlg.close();
    } catch (err) {
      notify(err.message);
    }
  });
  body.querySelector('#updatePrimaryBtn')?.addEventListener('click', async () => {
    if (primaryAction === 'open') {
      if (info.release_url) window.open(info.release_url, '_blank', 'noopener,noreferrer');
      return;
    }
    if (primaryAction === 'install') {
      try {
        latestStatus = await apiRequest('app/update/install', 'POST', {});
        renderDialog();
        syncAsideBadge();
      } catch (err) {
        notify(err.message);
      }
      return;
    }
    try {
      latestStatus = await apiRequest('app/update/download', 'POST', { auto_install: true });
      renderDialog();
      syncAsideBadge();
      schedulePoll();
    } catch (err) {
      latestStatus = { ...(latestStatus || {}), state: 'error', stage: '启动下载失败', error: err.message };
      renderDialog();
      syncAsideBadge();
    }
  });
}

function schedulePoll() {
  stopPoll();
  pollTimer = setTimeout(async () => {
    try {
      latestStatus = await apiRequest('app/update/status', 'GET');
      syncAsideBadge();
      const dlg = document.getElementById('updateDialog');
      if (dlg?.open) renderDialog();
      renderSettingsUpdaterCard();
      if (latestStatus.state === 'downloading' || latestStatus.state === 'verifying') {
        schedulePoll();
      } else if (latestStatus.state === 'installing') {
        notify('校验通过，正在启动新版本安装程序…');
      } else if (latestStatus.state === 'error' && latestStatus.error) {
        notify(latestStatus.error);
      }
    } catch {
      // Old server may already be shutting down during install transition.
    }
  }, 350);
}

export function openUpdateDialog() {
  const dlg = document.getElementById('updateDialog');
  if (!dlg) return;
  renderDialog();
  if (!dlg.open) dlg.showModal();
}

export async function checkForUpdates({ force = false, silent = true, openIfAvailable = false } = {}) {
  try {
    const info = await apiRequest(`app/update/check?force=${force ? '1' : '0'}`, 'GET');
    latestInfo = info;
    syncAsideBadge();
    renderSettingsUpdaterCard();

    if (info.has_update) {
      const shouldPopup = openIfAvailable || (!silent && !info.skipped) || (!hasAutoPrompted && !info.skipped);
      if (shouldPopup) {
        hasAutoPrompted = true;
        openUpdateDialog();
      }
    } else if (!silent) {
      notify(`当前已是最新版本 v${info.current_version || ''}`);
    }
    return info;
  } catch (err) {
    if (!silent) notify(err.message || '检查更新失败');
    return null;
  }
}

function renderSettingsUpdaterCard() {
  const card = document.getElementById('settingsUpdaterCard');
  if (!card) return;
  const info = latestInfo;
  const st = latestStatus || { state: 'idle' };
  const current = info?.current_version || document.getElementById('asideVersionBtn')?.dataset.version || '1.0.1';
  const mode = info?.install_mode || st.install_mode || 'source';
  const hasUpdate = Boolean(info?.has_update);

  const statusText = hasUpdate
    ? `发现新版本 v${info.latest_version}（当前 v${current}）`
    : (info ? `当前 v${current} 已是最新版本` : `当前版本 v${current}`);

  card.innerHTML = `
    <h2>软件版本与自动更新</h2>
    <div class="updater-settings-row">
      <div class="updater-settings-copy">
        <div class="updater-settings-title">
          <strong>VideoHot v${escapeHtml(current)}</strong>
          ${hasUpdate ? `<span class="update-ver-new">新版本 v${escapeHtml(info.latest_version)}</span>` : '<span class="badge">最新检查就绪</span>'}
        </div>
        <small>${escapeHtml(statusText)} · ${escapeHtml(modeLabel(mode))}</small>
      </div>
      <div class="updater-settings-actions">
        <button type="button" id="settingsCheckUpdateBtn">检查更新</button>
        ${hasUpdate ? `<button type="button" class="primary" id="settingsOpenUpdateBtn">立即更新</button>` : ''}
      </div>
    </div>
    <small>更新包将从 GitHub Releases 下载，并在安装前自动核对 <code>SHA256SUMS.txt</code>；升级过程不会覆盖你的对标账号、分类或口播数据。</small>
  `;

  card.querySelector('#settingsCheckUpdateBtn')?.addEventListener('click', async ev => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    btn.textContent = '检查中…';
    try {
      await checkForUpdates({ force: true, silent: false, openIfAvailable: true });
    } finally {
      btn.disabled = false;
      btn.textContent = '检查更新';
    }
  });
  card.querySelector('#settingsOpenUpdateBtn')?.addEventListener('click', () => openUpdateDialog());
}

export function mountSettingsUpdater(settingsEl) {
  if (!settingsEl || settingsEl.querySelector('#settingsUpdaterCard')) return;
  const card = document.createElement('section');
  card.id = 'settingsUpdaterCard';
  card.className = 'updater-settings-card';
  const healthEl = settingsEl.querySelector('.health-panel');
  if (healthEl) healthEl.after(card);
  else settingsEl.prepend(card);
  renderSettingsUpdaterCard();
}

export function initAutoUpdater() {
  const btn = document.getElementById('asideVersionBtn');
  if (btn && !btn.__vcaUpdaterBound) {
    btn.__vcaUpdaterBound = true;
    btn.addEventListener('click', () => {
      if (latestInfo?.has_update || (latestStatus && latestStatus.state !== 'idle')) {
        openUpdateDialog();
      } else {
        checkForUpdates({ force: true, silent: false, openIfAvailable: true });
      }
    });
  }

  // Hydrate current version immediately from /api/app/info
  apiRequest('app/info', 'GET')
    .then(info => {
      if (btn && info?.version) {
        btn.dataset.version = info.version;
        if (!latestInfo) latestInfo = { current_version: info.version, has_update: false, install_mode: info.frozen ? (info.portable ? 'portable' : 'installer') : 'source' };
        syncAsideBadge();
        renderSettingsUpdaterCard();
      }
    })
    .catch(() => {});

  // Restore any in-flight download progress if the page reloaded
  apiRequest('app/update/status', 'GET')
    .then(st => {
      if (st && st.state && st.state !== 'idle') {
        latestStatus = st;
        syncAsideBadge();
        if (st.state === 'downloading' || st.state === 'verifying') schedulePoll();
      }
    })
    .catch(() => {});

  // Silent startup check after initial UI settles
  setTimeout(() => {
    checkForUpdates({ force: false, silent: true, openIfAvailable: false });
  }, 2500);
}
