/**
 * Zero-build ES Module entry point for video-copy-analyzer workspace.
 * Wires modular health diagnostics, job controls, account CRUD helpers, and reader utilities.
 */
import * as api from './api.js';
import { mountSettingsHealth, mountEmptyOverviewBanner } from './health.js';
import { bindJobActions } from './jobs.js';
import * as accountsCrud from './accounts_crud.js';
import * as reader from './reader.js';
import * as intel from './intel.js';
import * as updater from './updater.js';

window.VcaModules = { api, accountsCrud, reader, intel, updater, mountSettingsHealth };
window.showIntel = (tab) => intel.showIntel(tab);
window.checkVideoHotUpdates = () => updater.checkForUpdates({ force: true, silent: false, openIfAvailable: true });

function attachWorkspaceHooks() {
  bindJobActions({
    toast: msg => typeof window.toast === 'function' && window.toast(msg),
    renderJobs: () => typeof window.renderJobs === 'function' && window.renderJobs(),
    refreshJobStatus: () => typeof window.refreshJobStatus === 'function' && window.refreshJobStatus(),
  });

  if (typeof window.showSettings === 'function' && !window.showSettings.__vcaHealthWrapped) {
    const prevShowSettings = window.showSettings;
    const wrapped = async function showSettingsWithHealth(...args) {
      const result = await prevShowSettings.apply(this, args);
      const settingsEl = document.querySelector('#main .settings');
      if (settingsEl) {
        mountSettingsHealth(settingsEl);
        updater.mountSettingsUpdater(settingsEl);
        intel.mountMcpSettings(settingsEl);
      }
      return result;
    };
    wrapped.__vcaHealthWrapped = true;
    window.showSettings = wrapped;
  }

  if (typeof window.showAccounts === 'function' && !window.showAccounts.__vcaOverviewWrapped) {
    const prevShowAccounts = window.showAccounts;
    const wrappedAccounts = async function showAccountsWithHealth(...args) {
      const result = await prevShowAccounts.apply(this, args);
      const mainEl = document.getElementById('main');
      const hasAccounts = document.querySelectorAll('[data-split-account]').length > 0;
      if (mainEl && !hasAccounts && mainEl.querySelector('.empty')) {
        mountEmptyOverviewBanner(mainEl, () => window.showSettings && window.showSettings());
      }
      return result;
    };
    wrappedAccounts.__vcaOverviewWrapped = true;
    window.showAccounts = wrappedAccounts;
  }
}

attachWorkspaceHooks();
updater.initAutoUpdater();
