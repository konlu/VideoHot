/**
 * Intelligence Studio module:
 * - Velocity & Breakout Radar (work_snapshots + breakout_ratio + interaction ratios)
 * - WeChat Channels Full-Network Keyword Video Search (Dark-Horse Discovery)
 * - Mobile sph/ Short-Link Batch Ingest
 * - Built-in Scheduled Radar Monitor + Webhook Alerts
 * - Account-level Monetization & Schedule Profile card
 * - Built-in Local MCP Server config card in Settings
 */

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const num = n => (n == null ? '—' : Number(n).toLocaleString('zh-CN'));
const pct = r => `${(Number(r || 0) * 100).toFixed(1)}%`;
const fmtDate = ts => (ts ? new Date(Number(ts) * 1000).toLocaleDateString('zh-CN') : '—');
const fmtTime = ts => (ts ? new Date(Number(ts) * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '尚未运行');
const safeUrl = u => (/^https?:\/\//i.test(u || '') ? esc(u) : '');

async function req(path, method = 'GET', body) {
  if (typeof window.api === 'function') return window.api(path, method, body);
  const r = await fetch('/api/' + path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  });
  const d = await r.json();
  if (!r.ok || d.ok === false) throw new Error(d.error || '请求失败');
  return d;
}

function notify(msg) {
  if (typeof window.toast === 'function') window.toast(msg);
}

const intelState = {
  tab: 'velocity',
  windowHours: 24,
  platform: 'all',
  category: '',
  groupByCategory: false,
  searchKeyword: '',
  searchItems: [],
  searchNextMarker: '',
  searchCategory: '黑马发现',
  searchAutoAnalyze: false,
  radarFilter: 'all',
  radarQuery: '',
};

const ico = name => (window.UI?.icon ? window.UI.icon(name) : '');
const intelCache = { velocity: new Map(), scheduler: null };
let intelSwitchSeq = 0;

function renderIntelShell(activeTab, bodyHtml) {
  const tabs = [
    ['velocity', '增速与黑马', 'trending'],
    ['scheduler', '自动盯盘', 'radar'],
  ];
  return `<div class="intel-studio">
    <div class="top intel-top">
      <div>
        <h1>雷达与发现</h1>
        <p class="subtitle">起量增速监控与自动定时巡检。</p>
      </div>
      <div class="platform-filters intel-tabs" role="tablist" aria-label="雷达与发现功能切换">
        ${tabs.map(([key, label, iconName]) => `<button type="button" role="tab" data-intel-tab="${key}" aria-selected="${activeTab === key}" class="${activeTab === key ? 'primary' : ''}">${ico(iconName)}<span>${label}</span></button>`).join('')}
      </div>
    </div>
    <div id="intelTabBody" class="intel-body">${bodyHtml}</div>
  </div>`;
}

const fmtSpeed = v => {
  const n = Number(v || 0);
  if (n >= 100) return Math.round(n).toLocaleString('zh-CN');
  if (n >= 10) return n.toFixed(0);
  return n.toFixed(1);
};
const fmtMultiple = v => {
  const n = Number(v || 0);
  if (n >= 10) return Math.round(n).toLocaleString('zh-CN');
  return n.toFixed(1);
};

let velReqSeq = 0;

function renderVelocityRow(item, mode, windowHours = 24) {
  const winLabel = windowHours <= 48 ? '24h' : '7 天';
  const spanH = windowHours <= 48 ? item.span_hours_24h : item.span_hours_7d;
  const spanDesc = spanH ? `近 ${spanH} 小时` : `近 ${winLabel}`;
  const medLikes = Math.round(item.account_median_likes || 0);
  const deltaTip = `${spanDesc}新增 ${num(item.delta_window)} 个点赞` +
    (item.delta_collects_24h || item.delta_shares_24h ? `（同期收藏 +${num(item.delta_collects_24h || 0)}，转发 +${num(item.delta_shares_24h || 0)}）` : '') +
    '，说明这条视频正在被平台持续推流';
  const speedTip = item.snapshot_count >= 2
    ? `按前后快照折算，平均每小时新增 ${fmtSpeed(item.likes_per_hour)} 个点赞，越高说明此刻推流越猛`
    : `按发布至今估算，平均每小时获得 ${fmtSpeed(item.likes_per_hour)} 个点赞（再次刷新后将切换为真实区间增速）`;
  const breakoutTip = `当前 ${num(item.likes)} 赞，是该账号平时中位点赞（${num(medLikes)} 赞）的 ${item.breakout_ratio} 倍，属于明显破圈选题`;
  const collectTip = `藏赞比 = 收藏 ÷ 点赞（${pct(item.collect_ratio)}）。越高代表干货/书单/收藏价值越强`;
  const shareTip = `转赞比 = 转发 ÷ 点赞（${pct(item.share_ratio)}）。越高代表情绪共鸣或社交传播力越强`;

  const ratioChips = [
    item.delta_window > 0 ? `<span class="signal-pill is-rising has-tip" data-tip="${esc(deltaTip)}">赞 +${num(item.delta_window)}</span>` : '',
    item.likes_per_hour >= 10 ? `<span class="signal-pill is-velocity has-tip" data-tip="${esc(speedTip)}">每小时 +${fmtSpeed(item.likes_per_hour)} 赞</span>` : '',
    item.breakout_ratio >= 1.8 ? `<span class="signal-pill is-breakout has-tip" data-tip="${esc(breakoutTip)}">超平时 ${fmtMultiple(item.breakout_ratio)} 倍</span>` : '',
    item.hard_proof ? `<span class="signal-pill is-proof has-tip" data-tip="微信底层返回的真实挂载组件：${esc((item.hard_proof_labels || ['实锤挂车']).join('、'))}">${esc((item.hard_proof_labels || ['实锤挂车'])[0])}</span>` : '',
    item.commerce_status === 'suspected' && !item.hard_proof ? `<span class="badge badge-commerce has-tip" data-tip="${esc(item.commerce_product ? 'AI 识别推广商品：' + item.commerce_product : 'AI 从口播/文案中识别出带货或引流线索')}">疑似带货</span>` : '',
  ].filter(Boolean).join('');

  const cleanTitle = String(item.title || '未命名作品').split(/\s*#/)[0].trim().slice(0, 48) || item.title || '未命名作品';
  const url = safeUrl(item.url);
  const copyPayload = url || (item.account_platform === 'channels'
    ? `视频号【${item.account_name || ''}】${cleanTitle} (ID: ${item.id})`
    : cleanTitle);
  const sourceBtn = url
    ? `<a class="sm ghost intel-link-btn has-tip" href="${url}" target="_blank" rel="noopener noreferrer" data-tip="在浏览器新标签页打开原视频">${ico('external')} 原视频</a><button type="button" class="sm ghost has-tip" data-copy-text="${esc(copyPayload)}" data-copy-kind="链接" data-tip="一键复制原视频链接">复制链接</button>`
    : `${item.has_media ? `<button type="button" class="sm ghost has-tip" data-preview-account="${esc(item.account_id)}" data-preview-work="${esc(item.id)}" data-preview-title="${esc(cleanTitle)}" data-copy-text="${esc(copyPayload)}" data-tip="直接在线播放已下载的本地原片">${ico('play')} 播放</button>` : ''}<button type="button" class="sm ghost has-tip" data-copy-text="${esc(copyPayload)}" data-copy-kind="视频口令" data-tip="视频号暂无公开网页直链；一键复制账号与标题口令，粘贴到微信搜索即可直达原视频">复制口令</button>`;

  return `<article class="intel-row-card" data-radar-work="${esc(item.id)}">
    <div class="intel-row-left">
      ${safeUrl(item.cover) ? `<img class="cover" src="${safeUrl(item.cover)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : '<div class="cover"></div>'}
      <div class="intel-row-copy">
        <div class="intel-row-title" title="${esc(item.title)}">${url ? `<a href="${url}" target="_blank" rel="noopener noreferrer">${esc(item.title)}</a>` : esc(item.title)}</div>
        <div class="intel-row-meta">
          <button type="button" class="work-account-link" data-jump-account="${esc(item.account_id)}" data-jump-work="${esc(item.id)}" data-jump-title="${esc(item.title)}">${item.account_starred ? '<span class="star-mark">★</span>' : ''}${esc(item.account_name)}</button>
          <span class="badge">${item.account_platform === 'douyin' ? '抖音' : '视频号'}</span>
          ${item.account_category ? `<span class="badge intel-cat-badge">${esc(item.account_category)}</span>` : ''}
          ${ratioChips}
          <span class="intel-ratio-group">
            <span class="intel-ratio-text has-tip" data-tip="${esc(collectTip)}">藏赞 ${pct(item.collect_ratio)}</span>
            <span class="intel-ratio-dot">·</span>
            <span class="intel-ratio-text has-tip" data-tip="${esc(shareTip)}">转赞 ${pct(item.share_ratio)}</span>
            <span class="intel-ratio-dot">·</span>
            <time class="work-date">${fmtDate(item.published)}</time>
          </span>
        </div>
      </div>
    </div>
    <div class="intel-row-stats">
      <div><strong>${num(item.likes)}</strong><small>点赞${mode === 'breakout' ? ` / 平时 ${num(medLikes)}` : ''}</small></div>
      <div><strong>${num(item.collects)}</strong><small>收藏</small></div>
      <div><strong>${num(item.shares)}</strong><small>转发</small></div>
    </div>
    <div class="intel-row-actions">
      ${sourceBtn}
      ${item.has_transcript ? `<button type="button" class="sm" data-read-account="${esc(item.account_id)}" data-read-work="${esc(item.id)}">查看文案</button>` : ''}
      <button type="button" class="sm ghost" data-jump-account="${esc(item.account_id)}" data-jump-work="${esc(item.id)}" data-jump-title="${esc(item.title)}">定位列表</button>
    </div>
  </article>`;
}

function resolveVelocityCategories(d) {
  if (Array.isArray(d?.categories) && d.categories.length) {
    return d.categories.map(c => ({
      category: String(c.category || '').trim() || '未分类',
      account_count: Number(c.account_count || 0),
    }));
  }
  const counts = new Map();
  const accs = Array.isArray(window.accountList) ? window.accountList : [];
  accs.forEach(a => {
    if (intelState.platform !== 'all' && a.platform !== intelState.platform) return;
    const cat = String(a.category || '').trim() || '未分类';
    counts.set(cat, (counts.get(cat) || 0) + 1);
  });
  if (counts.size) {
    return [...counts.entries()]
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN'))
      .map(([category, account_count]) => ({ category, account_count }));
  }
  [...(d?.rising || []), ...(d?.breakouts || [])].forEach(it => {
    const cat = String(it.account_category || '').trim() || '未分类';
    if (!counts.has(cat)) counts.set(cat, 0);
  });
  return [...counts.entries()].map(([category, account_count]) => ({ category, account_count }));
}

function groupWorksByCategory(items) {
  const buckets = new Map();
  (items || []).forEach(it => {
    const cat = String(it.account_category || '').trim() || '未分类';
    if (!buckets.has(cat)) buckets.set(cat, []);
    buckets.get(cat).push(it);
  });
  return [...buckets.entries()].map(([category, list]) => ({
    category,
    total: list.length,
    items: list.slice(0, 10),
  }));
}

function updateVelocityToolbar(host, d) {
  host.querySelectorAll('[data-vel-win]').forEach(btn => {
    const active = Number(btn.dataset.velWin) === intelState.windowHours;
    btn.classList.toggle('primary', active);
    btn.setAttribute('aria-pressed', String(active));
  });
  host.querySelectorAll('[data-vel-plat]').forEach(btn => {
    const active = btn.dataset.velPlat === intelState.platform;
    btn.classList.toggle('primary', active);
    btn.setAttribute('aria-pressed', String(active));
  });
  const groupBtn = host.querySelector('#velGroupToggle');
  if (groupBtn) {
    groupBtn.classList.toggle('primary', intelState.groupByCategory);
    groupBtn.setAttribute('aria-pressed', String(intelState.groupByCategory));
  }
  const catSelect = host.querySelector('#velCategorySelect');
  if (catSelect) {
    if (d) {
      const cats = resolveVelocityCategories(d);
      if (intelState.category && !cats.some(c => c.category === intelState.category)) {
        cats.unshift({ category: intelState.category, account_count: 0 });
      }
      const optionsHtml = '<option value="">全部账号分类</option>' + cats.map(c => {
        const label = c.account_count > 0 ? `${c.category} (${c.account_count})` : c.category;
        return `<option value="${esc(c.category)}">${esc(label)}</option>`;
      }).join('');
      if (catSelect.innerHTML !== optionsHtml) {
        catSelect.innerHTML = optionsHtml;
      }
    }
    catSelect.value = intelState.category;
    if (window.UI?.refresh) window.UI.refresh();
  }
  const statsBadge = host.querySelector('#velSnapStats');
  if (statsBadge && d) {
    statsBadge.textContent = `已存快照 ${num(d.snapshot_total)} 条 · 追踪 ${num(d.tracked_works)} 作品（已可算增速 ${num(d.multi_snapshot_works)} 条）`;
  }
  const seedBtn = host.querySelector('#seedSnapshotsBtn');
  if (seedBtn && d) {
    const unseeded = Number(d.unseeded_works ?? (d.tracked_works === 0 ? 1 : 0));
    if (unseeded > 0) {
      seedBtn.disabled = false;
      seedBtn.classList.add('primary');
      seedBtn.textContent = Number(d.total_works || 0) > 0 ? `建立基线快照（待建 ${num(unseeded)} 条）` : '建立基线快照';
      seedBtn.dataset.tip = '把还没记录过快照的作品按当前数据存为初始基线，下次刷新即可开始算增速';
    } else if (d.tracked_works > 0) {
      seedBtn.disabled = true;
      seedBtn.classList.remove('primary');
      seedBtn.textContent = '✓ 基线快照已建立';
      seedBtn.dataset.tip = '全部作品已保存第 1 轮基线快照，无需重复建立；隔几小时在「对标账号」或「自动盯盘」再刷一次即可开始算增速';
    } else {
      seedBtn.disabled = true;
      seedBtn.classList.remove('primary');
      seedBtn.textContent = '建立基线快照';
      seedBtn.dataset.tip = '请先添加对标账号并同步作品，系统会自动保存初始基线快照';
    }
  }
}

let velRailCleanup = null;

function resolveSectionGroups(items, serverGroups) {
  if (!intelState.groupByCategory) return [];
  return (Array.isArray(serverGroups) && serverGroups.length) ? serverGroups : groupWorksByCategory(items);
}

function renderVelocitySectionContent(items, groups, mode, emptyTitle, emptyDesc) {
  if (!intelState.groupByCategory) {
    return `<div class="intel-list">${items.length ? items.map(x => renderVelocityRow(x, mode, intelState.windowHours)).join('') : `<div class="empty"><h3>${esc(emptyTitle)}</h3><p>${esc(emptyDesc)}</p></div>`}</div>`;
  }
  if (!groups.length) {
    return `<div class="empty"><h3>${esc(emptyTitle)}</h3><p>${esc(emptyDesc)}</p></div>`;
  }
  return `<div class="intel-cat-groups">${groups.map(g => `
    <div class="intel-cat-group" data-vel-cat-group="${esc(g.category)}" data-vel-group-key="${mode}:${esc(g.category)}">
      <div class="intel-cat-group-head">
        <div class="intel-cat-group-title">
          <span class="badge intel-cat-badge">${esc(g.category)}</span>
          <small>展示 ${num(g.items.length)}${g.total > g.items.length ? ` / 共 ${num(g.total)} 条` : ' 条'}</small>
        </div>
        <button type="button" class="sm ghost" data-vel-focus-cat="${esc(g.category)}">只看此类</button>
      </div>
      <div class="intel-list">${g.items.map(x => renderVelocityRow(x, mode, intelState.windowHours)).join('')}</div>
    </div>`).join('')}</div>`;
}

function buildVelocityRailMarkup(risingGroups, breakoutGroups) {
  if (!intelState.groupByCategory) return '';
  const makeTicks = (groups, mode, sectionName, isSecondSection = false) => groups.map((g, idx) => {
    const first = g.items?.[0];
    const preview = first ? String(first.title || '').split(/\s*#/)[0].trim().slice(0, 42) : '';
    const metric = first
      ? (mode === 'breakout' ? `超平时 ${fmtMultiple(first.breakout_ratio)} 倍 · ${num(first.likes)} 赞` : (first.delta_window > 0 ? `+${num(first.delta_window)} 赞` : `每小时 +${fmtSpeed(first.likes_per_hour)} 赞`))
      : '';
    const extraCls = (mode === 'rising' && idx === 0 ? ' is-active' : '') + (isSecondSection && idx === 0 ? ' is-section-gap' : '');
    return `<button type="button" class="intel-rail-tick${extraCls}" data-rail-target="${mode}:${esc(g.category)}" data-rail-section="${esc(sectionName)}" data-rail-cat="${esc(g.category)}" data-rail-count="${g.total}" data-rail-preview="${esc(preview)}" data-rail-metric="${esc(metric)}" aria-label="定位到 ${esc(sectionName)} · ${esc(g.category)}"><span class="intel-rail-bar"></span></button>`;
  }).join('');

  const rTicks = makeTicks(risingGroups, 'rising', '正在起量', false);
  const bTicks = makeTicks(breakoutGroups, 'breakout', '破圈黑马', Boolean(rTicks));
  if (!rTicks && !bTicks) return '';
  return `<div class="intel-vel-rail" role="navigation" aria-label="分类快速定位条">
    <div class="intel-rail-track">
      ${rTicks}${bTicks}
    </div>
    <div class="intel-rail-popover" role="tooltip" aria-hidden="true"></div>
  </div>`;
}

function bindVelocityRail(listWrap) {
  if (velRailCleanup) {
    velRailCleanup();
    velRailCleanup = null;
  }
  const rail = listWrap.querySelector('.intel-vel-rail');
  if (!rail) return;
  const ticks = [...rail.querySelectorAll('.intel-rail-tick')];
  const popover = rail.querySelector('.intel-rail-popover');
  const groups = [...listWrap.querySelectorAll('[data-vel-group-key]')];
  if (!ticks.length || !groups.length) return;

  const tickByKey = new Map(ticks.map(t => [t.dataset.railTarget, t]));
  const groupByKey = new Map(groups.map(g => [g.dataset.velGroupKey, g]));

  const setActive = key => {
    ticks.forEach(t => t.classList.toggle('is-active', t.dataset.railTarget === key));
  };

  let lockActiveUntil = 0;
  let hideTimer = 0;
  const showPopover = tick => {
    if (!popover || !tick) return;
    clearTimeout(hideTimer);
    const section = tick.dataset.railSection || '';
    const cat = tick.dataset.railCat || '';
    const count = tick.dataset.railCount || '0';
    const preview = tick.dataset.railPreview || '';
    const metric = tick.dataset.railMetric || '';
    popover.innerHTML = `
      <div class="intel-rail-pop-head">
        <strong>${esc(cat)}</strong>
        <span>${esc(section)} · ${esc(count)} 条</span>
      </div>
      ${preview ? `<p class="intel-rail-pop-preview">${esc(preview)}</p>` : ''}
      ${metric ? `<small class="intel-rail-pop-meta">${esc(metric)}</small>` : ''}`;
    const railRect = rail.getBoundingClientRect();
    const tickRect = tick.getBoundingClientRect();
    const top = Math.max(0, tickRect.top - railRect.top + tickRect.height / 2 - 26);
    popover.style.top = `${Math.round(top)}px`;
    popover.classList.add('is-visible');
    popover.setAttribute('aria-hidden', 'false');
  };

  const hidePopover = () => {
    if (!popover) return;
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => {
      popover.classList.remove('is-visible');
      popover.setAttribute('aria-hidden', 'true');
    }, 90);
  };

  ticks.forEach(tick => {
    tick.addEventListener('mouseenter', () => showPopover(tick));
    tick.addEventListener('focus', () => showPopover(tick));
    tick.addEventListener('mouseleave', hidePopover);
    tick.addEventListener('blur', hidePopover);
    tick.addEventListener('click', () => {
      const key = tick.dataset.railTarget;
      const target = groupByKey.get(key);
      if (!target) return;
      lockActiveUntil = Date.now() + 700;
      setActive(key);
      target.scrollIntoView({ behavior: 'smooth', block: 'start' });
      target.classList.remove('is-rail-flash');
      void target.offsetWidth;
      target.classList.add('is-rail-flash');
      setTimeout(() => target.classList.remove('is-rail-flash'), 1100);
    });
  });

  let rafPending = false;
  const syncActiveOnScroll = () => {
    rafPending = false;
    if (!listWrap.isConnected) {
      if (velRailCleanup) velRailCleanup();
      return;
    }
    if (Date.now() < lockActiveUntil) return;
    const anchorY = 140;
    let best = groups[0];
    let bestScore = Infinity;
    for (const g of groups) {
      const rect = g.getBoundingClientRect();
      const dist = rect.top <= anchorY && rect.bottom >= anchorY ? 0 : Math.abs(rect.top - anchorY);
      if (dist < bestScore) {
        bestScore = dist;
        best = g;
      }
    }
    if (best && tickByKey.has(best.dataset.velGroupKey)) {
      setActive(best.dataset.velGroupKey);
    }
  };

  const onScroll = () => {
    if (!rafPending) {
      rafPending = true;
      requestAnimationFrame(syncActiveOnScroll);
    }
  };
  window.addEventListener('scroll', onScroll, { passive: true });
  syncActiveOnScroll();

  velRailCleanup = () => {
    clearTimeout(hideTimer);
    window.removeEventListener('scroll', onScroll);
  };
}

function paintVelocityData(host, d) {
  const listWrap = host.querySelector('#intelVelocityLists');
  if (!listWrap) return;
  updateVelocityToolbar(host, d);
  const matchCat = item => !intelState.category || (String(item.account_category || '').trim() || '未分类') === intelState.category;
  const risingList = (d.rising || []).filter(matchCat);
  const breakoutsList = (d.breakouts || []).filter(matchCat);
  const risingGroups = resolveSectionGroups(risingList, d.rising_groups);
  const breakoutGroups = resolveSectionGroups(breakoutsList, d.breakout_groups);
  const winName = intelState.windowHours === 24 ? '近 24 小时' : '近 7 天';
  const catScopeLabel = intelState.category ? ` · 分类：${esc(intelState.category)}` : (intelState.groupByCategory ? ' · 按账号分类' : '');
  const railHtml = buildVelocityRailMarkup(risingGroups, breakoutGroups);
  const unseeded = Number(d.unseeded_works ?? (d.tracked_works === 0 ? 1 : 0));
  let snapNoticeHtml = '';
  if (d.multi_snapshot_works === 0) {
    if (d.tracked_works === 0 && Number(d.total_works || 0) === 0) {
      snapNoticeHtml = `<div class="notice intel-hint">库里还没有作品：先去「对标账号」添加账号并同步一次，系统会自动记录第 1 轮基线快照。</div>`;
    } else if (unseeded > 0) {
      snapNoticeHtml = `<div class="notice intel-hint">还有 ${num(unseeded)} 条作品未记录初始基线：点右上角「建立基线快照」记录起点，隔几小时在「对标账号 / 自动盯盘」再刷一次，这里就会算出每条作品的真实涨赞速度。</div>`;
    } else {
      snapNoticeHtml = `<div class="notice intel-hint is-ready">✓ 已为全部 ${num(d.tracked_works)} 条作品保存第 1 轮基线快照（无需重复点击建立）。隔几小时后在「对标账号」刷新一次，或在「自动盯盘」开启定时追踪获取第 2 轮数据，即可算出真实涨赞速度。</div>`;
    }
  }
  const sectionsHtml = `
    ${snapNoticeHtml}
    <section class="intel-section">
      <div class="intel-section-head"><h2 class="intel-heading-with-icon">${ico('flame')}<span>正在起量（${winName}涨赞最快${catScopeLabel}）</span></h2><small>对比历史快照，帮你抓住此刻正在被推流的黄金跟拍窗口</small></div>
      ${renderVelocitySectionContent(risingList, risingGroups, 'rising', '当前筛选下暂无明显起量作品', '切换时间窗口、账号分类，或隔一段时间再次刷新对标账号即可捕获新起量视频。')}
    </section>
    <section class="intel-section">
      <div class="intel-section-head"><h2 class="intel-heading-with-icon">${ico('bolt')}<span>破圈黑马（点赞超账号平时 1.8 倍以上${catScopeLabel}）</span></h2><small>拿单条点赞 ÷ 该账号平时中位点赞，小号突然跑出的爆款选题最值得借鉴</small></div>
      ${renderVelocitySectionContent(breakoutsList, breakoutGroups, 'breakout', '当前筛选下暂无高爆发作品', '同步对标账号作品后会自动计算每条视频相对账号平时的爆发倍数。')}
    </section>`;

  listWrap.innerHTML = railHtml
    ? `<div class="intel-vel-layout">${railHtml}<div class="intel-vel-main">${sectionsHtml}</div></div>`
    : sectionsHtml;

  bindVelocityRail(listWrap);

  listWrap.querySelectorAll('[data-vel-focus-cat]').forEach(btn => {
    btn.onclick = () => {
      intelState.category = btn.dataset.velFocusCat || '';
      intelState.groupByCategory = false;
      loadVelocityLists(host).catch(e => notify(e.message));
    };
  });
}

async function loadVelocityLists(host) {
  const reqId = ++velReqSeq;
  const listWrap = host.querySelector('#intelVelocityLists');
  if (!listWrap) return;
  const cacheKey = `${intelState.windowHours}:${intelState.platform}:${intelState.category}:${intelState.groupByCategory ? 1 : 0}`;
  const cached = intelCache.velocity.get(cacheKey);
  updateVelocityToolbar(host, cached || null);
  if (cached) {
    paintVelocityData(host, cached);
  } else {
    listWrap.classList.add('is-loading');
  }
  try {
    const qs = new URLSearchParams({
      window_hours: String(intelState.windowHours),
      platform: intelState.platform,
      limit: '30',
      ...(intelState.category ? { category: intelState.category } : {}),
      ...(intelState.groupByCategory ? { group_by_category: '1' } : {}),
    });
    const d = await req(`analytics/radar?${qs.toString()}`);
    intelCache.velocity.set(cacheKey, d);
    if (reqId !== velReqSeq || !listWrap.isConnected) return;
    paintVelocityData(host, d);
  } finally {
    if (reqId === velReqSeq && listWrap.isConnected) {
      listWrap.classList.remove('is-loading');
    }
  }
}

async function renderVelocityTab(host) {
  const guideSeen = (() => { try { return localStorage.getItem('vca-vel-guide-closed') === '1'; } catch { return false; } })();
  host.innerHTML = `<div class="intel-pane">
    <details class="intel-guide" ${guideSeen ? '' : 'open'}>
      <summary><strong class="intel-heading-with-icon">${ico('sparkle')}<span>这个板块怎么用？（3 步抓正在起量的爆款）</span></strong><span>鼠标悬停在任意指标胶囊上可看解释 · 点击收起/展开</span></summary>
      <div class="intel-guide-steps">
        <div><b>① 先记起点</b><p>添加或刷新对标账号时系统会自动记录第 1 轮基线快照（若有历史旧作品未记录，可点右侧「建立基线快照」补建）。</p></div>
        <div><b>② 隔段时间再刷</b><p>过几小时或开启「自动盯盘」自动再刷，系统算出前后差值，把<strong>此刻正在疯涨</strong>的视频排到最前，避免抄半年前的过时爆款。</p></div>
        <div><b>③ 看指标选选题</b><p><strong>赞 +N / 每小时涨赞</strong> = 推流猛度；<strong>超平时 N 倍</strong> = 选题破圈力；<strong>藏赞比</strong> = 干货价值；<strong>转赞比</strong> = 情绪传播力。看中后点右侧「查看文案」或「原视频/复制口令」直达。</p></div>
      </div>
    </details>
    <div class="intel-toolbar">
      <div class="platform-filters" role="group" aria-label="对比时间窗口">
        <button type="button" data-vel-win="24" class="has-tip ${intelState.windowHours === 24 ? 'primary' : ''}" aria-pressed="${intelState.windowHours === 24}" data-tip="对比最近 24 小时内的快照增量，适合抓当天正在起势的新爆款">近 24 小时</button>
        <button type="button" data-vel-win="168" class="has-tip ${intelState.windowHours === 168 ? 'primary' : ''}" aria-pressed="${intelState.windowHours === 168}" data-tip="对比最近 7 天内的累计增量，适合复盘本周持续走高的长尾爆款">近 7 天</button>
      </div>
      <div class="platform-filters" role="group" aria-label="平台筛选">
        ${[['all', '全部平台'], ['channels', '视频号'], ['douyin', '抖音']].map(([k, lbl]) => `<button type="button" data-vel-plat="${k}" class="${intelState.platform === k ? 'primary' : ''}" aria-pressed="${intelState.platform === k}">${lbl}</button>`).join('')}
      </div>
      <div class="intel-cat-select-wrap has-tip" data-tip="按对标账号分类筛选榜单，避免大类作品过多挤掉小赛道黑马">
        <select id="velCategorySelect" aria-label="按账号分类筛选">
          <option value="">全部账号分类</option>
        </select>
      </div>
      <button type="button" id="velGroupToggle" class="intel-group-toggle has-tip ${intelState.groupByCategory ? 'primary' : ''}" aria-pressed="${intelState.groupByCategory}" data-tip="开启后按账号分类分块展示各赛道起量与黑马作品">${ico('folder')}<span>按分类显示</span></button>
      <div class="intel-toolbar-right">
        <span id="velSnapStats" class="badge has-tip" data-tip="每次刷新作品时系统都会自动存一条快照；有至少 2 条不同时间快照的作品就能精确算出涨赞速度">正在读取快照统计…</span>
        <button type="button" id="seedSnapshotsBtn" class="has-tip" data-tip="把还没记录过快照的作品按当前数据存为初始基线，下次刷新即可开始算增速">建立基线快照</button>
      </div>
    </div>
    <div id="intelVelocityLists" class="intel-velocity-lists"><div class="intel-loading">正在计算历史快照增速与爆发倍数…</div></div>
  </div>`;

  const guideEl = host.querySelector('.intel-guide');
  guideEl?.addEventListener('toggle', () => {
    try { localStorage.setItem('vca-vel-guide-closed', guideEl.open ? '0' : '1'); } catch {}
  });

  host.querySelectorAll('[data-vel-win]').forEach(btn => {
    btn.onclick = () => {
      const next = Number(btn.dataset.velWin);
      if (next === intelState.windowHours) return;
      intelState.windowHours = next;
      loadVelocityLists(host).catch(e => notify(e.message));
    };
  });
  host.querySelectorAll('[data-vel-plat]').forEach(btn => {
    btn.onclick = () => {
      const next = btn.dataset.velPlat;
      if (next === intelState.platform) return;
      intelState.platform = next;
      loadVelocityLists(host).catch(e => notify(e.message));
    };
  });
  const catSelect = host.querySelector('#velCategorySelect');
  if (catSelect) {
    catSelect.onchange = () => {
      const next = catSelect.value || '';
      if (next === intelState.category && !intelState.groupByCategory) return;
      intelState.category = next;
      if (next) intelState.groupByCategory = false;
      loadVelocityLists(host).catch(e => notify(e.message));
    };
  }
  const groupBtn = host.querySelector('#velGroupToggle');
  if (groupBtn) {
    groupBtn.onclick = () => {
      intelState.groupByCategory = !intelState.groupByCategory;
      if (intelState.groupByCategory) intelState.category = '';
      loadVelocityLists(host).catch(e => notify(e.message));
    };
  }
  const seedBtn = host.querySelector('#seedSnapshotsBtn');
  if (seedBtn) {
    seedBtn.onclick = async () => {
      seedBtn.disabled = true;
      try {
        const res = await req('analytics/seed-snapshots', 'POST', {});
        intelCache.velocity.clear();
        notify(res.seeded ? `已为 ${res.seeded} 条作品建立初始快照，下次刷新即可计算增速` : '全部作品已有基线快照，无需重复建立');
        await loadVelocityLists(host);
      } catch (e) { notify(e.message); }
      finally { seedBtn.disabled = false; }
    };
  }
  await loadVelocityLists(host);
}

function renderDiscoverTab(host) {
  const list = intelState.searchItems || [];
  host.innerHTML = `<div class="intel-pane">
    <div class="intel-card">
      <form id="discoverSearchForm" class="intel-search-bar">
        <input id="discoverKeyword" value="${esc(intelState.searchKeyword)}" placeholder="输入行业词或选题词（如：知青故事、历史人物、养生书单）" autocomplete="off">
        <input id="discoverCategory" class="intel-cat-input" value="${esc(intelState.searchCategory)}" placeholder="入库分类">
        <label class="intel-inline-check"><input type="checkbox" id="discoverAutoAnalyze" ${intelState.searchAutoAnalyze ? 'checked' : ''}><span>入库后自动转写并识别带货</span></label>
        <button type="submit" class="primary" id="discoverSearchBtn">搜视频号黑马</button>
      </form>
      <small class="intel-sub-note">直接调用本地微信视频号全网搜索接口（<code>finderSearch</code>），自动按互动结构比与账号体量计算黑马分，一键收进对标库。</small>
    </div>
    <div id="discoverResults" class="intel-list">
      ${list.length ? list.map((it, idx) => `
        <article class="intel-row-card" data-discover-idx="${idx}">
          <div class="intel-row-left">
            ${safeUrl(it.cover) ? `<img class="cover" src="${safeUrl(it.cover)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : '<div class="cover"></div>'}
            <div class="intel-row-copy">
              <div class="intel-row-title" title="${esc(it.title)}">${esc(it.title)}</div>
              <div class="intel-row-meta">
                <strong>${esc(it.author_name)}</strong>
                ${it.is_dark_horse ? '<span class="signal-pill is-breakout">小号黑马</span>' : ''}
                <span class="signal-pill is-velocity">黑马分 ${it.dark_horse_score}</span>
                ${it.hard_proof ? `<span class="signal-pill is-proof">${esc((it.hard_proof_labels || ['实锤挂车'])[0])}</span>` : ''}
                ${it.already_tracked ? '<span class="badge">已在对标库</span>' : ''}
                <span class="intel-ratio-text">藏赞 ${pct(it.collect_ratio)} · 转赞 ${pct(it.share_ratio)}</span>
                <time class="work-date">${fmtDate(it.published)}</time>
              </div>
            </div>
          </div>
          <div class="intel-row-stats">
            <div><strong>${num(it.likes)}</strong><small>点赞</small></div>
            <div><strong>${num(it.collects)}</strong><small>收藏</small></div>
            <div><strong>${num(it.shares)}</strong><small>转发</small></div>
          </div>
          <div class="intel-row-actions">
            <button type="button" class="sm primary" data-adopt-idx="${idx}" data-adopt-analyze="0">${it.already_tracked ? '收录该作品' : '收进对标库'}</button>
            <button type="button" class="sm" data-adopt-idx="${idx}" data-adopt-analyze="1">入库并分析</button>
          </div>
        </article>`).join('') : '<div class="empty"><h3>输入关键词，直接挖掘全网黑马视频</h3><p>不需要先知道账号名，搜索结果里看到高转发/高收藏的小号黑马，点一下就能收进对标库。</p></div>'}
    </div>
    ${intelState.searchNextMarker ? `<div class="intel-more-bar"><button type="button" id="discoverLoadMore">加载下一页结果</button></div>` : ''}
  </div>`;

  const form = host.querySelector('#discoverSearchForm');
  form.onsubmit = async e => {
    e.preventDefault();
    const kw = host.querySelector('#discoverKeyword').value.trim();
    intelState.searchKeyword = kw;
    intelState.searchCategory = host.querySelector('#discoverCategory').value.trim() || '黑马发现';
    intelState.searchAutoAnalyze = host.querySelector('#discoverAutoAnalyze').checked;
    if (!kw) { notify('请输入搜索关键词'); return; }
    const btn = host.querySelector('#discoverSearchBtn');
    btn.disabled = true; btn.textContent = '搜索中…';
    try {
      const d = await req('channels/search-videos', 'POST', { keyword: kw });
      intelState.searchItems = d.items || [];
      intelState.searchNextMarker = d.next_marker || '';
      notify(`找到 ${intelState.searchItems.length} 条相关视频号作品`);
      renderDiscoverTab(host);
    } catch (err) {
      notify(err.message);
      btn.disabled = false; btn.textContent = '搜视频号黑马';
    }
  };

  const moreBtn = host.querySelector('#discoverLoadMore');
  if (moreBtn) {
    moreBtn.onclick = async () => {
      moreBtn.disabled = true; moreBtn.textContent = '加载中…';
      try {
        const d = await req('channels/search-videos', 'POST', { keyword: intelState.searchKeyword, next_marker: intelState.searchNextMarker });
        const existing = new Set(intelState.searchItems.map(x => x.id));
        (d.items || []).forEach(x => { if (!existing.has(x.id)) intelState.searchItems.push(x); });
        intelState.searchNextMarker = d.next_marker || '';
        renderDiscoverTab(host);
      } catch (err) { notify(err.message); moreBtn.disabled = false; moreBtn.textContent = '加载下一页结果'; }
    };
  }

  host.querySelectorAll('[data-adopt-idx]').forEach(btn => {
    btn.onclick = async () => {
      const idx = Number(btn.dataset.adoptIdx);
      const item = intelState.searchItems[idx];
      if (!item) return;
      const autoAnalyze = btn.dataset.adoptAnalyze === '1' || host.querySelector('#discoverAutoAnalyze').checked;
      const category = host.querySelector('#discoverCategory').value.trim() || '黑马发现';
      btn.disabled = true;
      try {
        const res = await req('channels/adopt-video', 'POST', { ...item, category, auto_analyze: autoAnalyze });
        item.already_tracked = true;
        item.tracked_account_id = res.account_id;
        notify(res.job_id ? `已收进对标库并加入分析队列：${item.author_name}` : `已收进对标库：${item.author_name}`);
        if (typeof window.loadAccounts === 'function') window.loadAccounts().catch(() => {});
        renderDiscoverTab(host);
      } catch (err) { notify(err.message); btn.disabled = false; }
    };
  });
}

function fmtInterval(m) {
  const n = Number(m || 60);
  return n >= 60 ? `每 ${n / 60} 小时` : `每 ${n} 分钟`;
}

function paintSchedulerState(host, state) {
  const cfg = state.settings || {};
  const targets = state.targets || [];
  const runs = state.runs || [];
  const enabledCount = targets.filter(t => t.enabled).length;
  const starredCount = targets.filter(t => t.starred).length;

  const matchesFilter = t => {
    if (intelState.radarFilter === 'enabled' && !t.enabled) return false;
    if (intelState.radarFilter === 'starred' && !t.starred) return false;
    const q = (intelState.radarQuery || '').trim().toLowerCase();
    if (q && !`${t.name || ''} ${t.category || ''}`.toLowerCase().includes(q)) return false;
    return true;
  };
  const visibleTargets = targets.filter(matchesFilter);

  const renderTargetCard = t => {
    const initial = esc((t.name || '?').slice(0, 1));
    const avatarUrl = safeUrl(t.avatar);
    const avatarHtml = avatarUrl
      ? `<img class="radar-acc-avatar-img" src="${avatarUrl}" alt="" loading="lazy" referrerpolicy="no-referrer">`
      : `<span class="radar-acc-avatar">${initial}</span>`;
    const statusText = t.last_run_at
      ? `${fmtTime(t.last_run_at)} · ${esc(t.last_summary || (t.last_status === 'ok' ? '已检查' : t.last_status))}`
      : '尚未检查';
    return `<article class="radar-account-card ${t.enabled ? 'is-active' : ''}" data-radar-row="${esc(t.id)}">
      <div class="radar-acc-id">
        ${avatarHtml}
        <div class="radar-acc-copy">
          <div class="radar-acc-name">
            <button type="button" class="work-account-link" data-jump-account="${esc(t.id)}">${t.starred ? '<span class="star-mark">★</span>' : ''}${esc(t.name)}</button>
            <span class="radar-state-dot ${t.enabled ? 'is-on' : ''}">${t.enabled ? '盯盘中' : '未开启'}</span>
          </div>
          <div class="radar-acc-sub">
            <span>${t.platform === 'douyin' ? '抖音' : '视频号'}</span>
            ${t.category ? `<span>· ${esc(t.category)}</span>` : ''}
            <span class="radar-last-run" title="${esc(statusText)}">· ${statusText}</span>
          </div>
        </div>
      </div>

      <div class="radar-acc-controls">
        <label class="radar-ctrl-chip has-tip" data-tip="隔多久自动帮这个账号刷一次最新作品并记下数据快照">
          <span>频率</span>
          <select data-r-interval>
            ${[15, 30, 60, 180, 360, 720].map(m => `<option value="${m}" ${t.interval_minutes === m ? 'selected' : ''}>${fmtInterval(m)}</option>`).join('')}
          </select>
        </label>

        <label class="radar-ctrl-chip has-tip" data-tip="开启后，只要这个账号发了新片或某条视频突然起量，就自动排队转写逐字稿并识别带货，不用你手动点">
          <input type="checkbox" data-r-auto ${t.auto_analyze ? 'checked' : ''}>
          <span>新片/起量自动转写</span>
        </label>

        <label class="radar-ctrl-chip ${t.auto_analyze ? '' : 'is-dim'} has-tip" data-tip="设为 0 表示只要发新片就自动转写；设为 200 表示等视频涨到 200 赞以上才自动转写，省时间省算力">
          <span>赞 ≥</span>
          <input type="number" min="0" step="50" data-r-minlikes value="${t.min_likes}" class="radar-min-input" ${t.auto_analyze ? '' : 'disabled'}>
        </label>
      </div>

      <div class="radar-acc-right">
        <button type="button" class="sm ghost has-tip" data-r-check="${esc(t.id)}" data-tip="立刻为这个账号执行一次增量检查并记录快照">单检</button>
        <label class="vca-switch has-tip" data-tip="${t.enabled ? '点击关闭该账号的自动盯盘' : '点击开启该账号的自动盯盘（即时保存）'}">
          <input type="checkbox" data-r-enabled ${t.enabled ? 'checked' : ''} aria-label="开启 ${esc(t.name)} 自动盯盘">
          <span class="vca-switch-track"></span>
        </label>
      </div>
    </article>`;
  };

  host.innerHTML = `<div class="radar-studio intel-pane">
    <section class="radar-hero-card">
      <div class="radar-hero-main">
        <div class="radar-hero-title">
          <h2 class="intel-heading-with-icon">${ico('radar')}<span>无人值守自动盯盘</span></h2>
          <span class="radar-live-pill ${cfg.enabled ? 'is-on' : ''}">${cfg.enabled ? `运行中 · 正在盯 ${enabledCount} 个账号` : `已暂停 · 已选 ${enabledCount} 个账号`}</span>
        </div>
        <p class="radar-hero-desc">不用每天手动点「刷新全部」：电脑开着微信时，后台按设定频率自动刷新选中的对标账号，记下快照供「增速与黑马」算涨赞速度；发现新片或起量视频时，可选自动转写并推送提醒。</p>
      </div>
      <div class="radar-hero-actions">
        <label class="radar-master-toggle has-tip" data-tip="总开关：关闭后所有账号的定时任务都会暂停，但保留你的勾选配置">
          <span>定时总开关</span>
          <span class="vca-switch"><input type="checkbox" id="radarGlobalEnabled" ${cfg.enabled ? 'checked' : ''}><span class="vca-switch-track"></span></span>
        </label>
        <button type="button" id="enableStarredRadar" class="has-tip" data-tip="一键为你标了 ★ 星标的 ${starredCount} 个重点对标账号开启自动盯盘">盯紧全部星标 (${starredCount})</button>
        <button type="button" id="runRadarNow" class="primary has-tip" data-tip="立刻把所有已开启盯盘的账号刷新一轮并更新快照">立即巡检一次</button>
      </div>
    </section>

    <section class="radar-notify-bar">
      <div class="radar-notify-group">
        <label class="radar-ctrl-chip has-tip" data-tip="新开启盯盘的账号默认采用这个检查频率">
          <span>默认频率</span>
          <select id="radarDefaultInterval">
            ${[15, 30, 60, 180, 360, 720].map(m => `<option value="${m}" ${Number(cfg.default_interval) === m ? 'selected' : ''}>${fmtInterval(m)}</option>`).join('')}
          </select>
        </label>
        <div class="radar-webhook-wrap">
          <span class="radar-webhook-label has-tip" data-tip="在飞书群 / 钉钉群添加一个自定义机器人，把 Webhook 地址粘进来；巡检发现新片或爆发黑马时会自动往群里发简报（不填则只在网页内记录）">新爆款群提醒（选填）</span>
          <input id="radarWebhookUrl" class="intel-webhook-input" value="${esc(cfg.webhook_url || '')}" placeholder="粘贴飞书 / 钉钉群机器人 Webhook 地址，有新片或爆款自动发群消息">
        </div>
        <button type="button" id="saveRadarGlobal">保存提醒设置</button>
      </div>
    </section>

    <section class="intel-section">
      <div class="radar-list-head">
        <div class="radar-list-title">
          <h2>盯盘账号列表</h2>
          <div class="platform-filters" role="group" aria-label="筛选盯盘账号">
            <button type="button" data-rf="all" class="${intelState.radarFilter === 'all' ? 'primary' : ''}">全部 (${targets.length})</button>
            <button type="button" data-rf="enabled" class="${intelState.radarFilter === 'enabled' ? 'primary' : ''}">盯盘中 (${enabledCount})</button>
            <button type="button" data-rf="starred" class="${intelState.radarFilter === 'starred' ? 'primary' : ''}">星标 (${starredCount})</button>
          </div>
        </div>
        <div class="radar-list-tools">
          <input type="search" id="radarAccSearch" class="radar-search-input" value="${esc(intelState.radarQuery)}" placeholder="搜索账号名或分类…">
          <small>每项修改均自动保存，无需逐条点保存</small>
        </div>
      </div>

      <div class="radar-cards-list">
        ${visibleTargets.length ? visibleTargets.map(renderTargetCard).join('') : '<div class="empty"><h3>当前筛选下没有账号</h3><p>切换上方筛选条件，或点「盯紧全部星标」快速开启。</p></div>'}
      </div>
    </section>

    <section class="intel-section">
      <div class="intel-section-head"><h2>最近巡检记录</h2><small>每次自动或手动巡检的结果都会记在这里</small></div>
      <div class="intel-list">
        ${runs.length ? runs.map(r => `<div class="intel-log-row is-${esc(r.status || 'ok')}">
          <div class="radar-log-main">
            <span class="radar-log-dot is-${esc(r.status || 'ok')}"></span>
            <button type="button" class="work-account-link" data-jump-account="${esc(r.account_id)}">${esc(r.account_name || r.account_id)}</button>
            <span>${esc(r.summary || r.status)}</span>
          </div>
          <small>${fmtTime(r.started_at)}</small>
        </div>`).join('') : '<div class="empty"><h3>还没有巡检记录</h3><p>打开至少 1 个账号的开关后，点右上角「立即巡检一次」即可看到结果。</p></div>'}
      </div>
    </section>
  </div>`;

  const saveGlobal = async (showMsg = true) => {
    await req('radar/settings', 'POST', {
      enabled: host.querySelector('#radarGlobalEnabled').checked,
      default_interval: Number(host.querySelector('#radarDefaultInterval').value),
      webhook_url: host.querySelector('#radarWebhookUrl').value.trim(),
    });
    if (showMsg) notify('自动盯盘设置已保存');
  };

  host.querySelector('#radarGlobalEnabled').onchange = async e => {
    const on = e.currentTarget.checked;
    try {
      await saveGlobal(false);
      notify(on ? '已开启后台自动盯盘' : '已暂停后台自动盯盘');
      await renderSchedulerTab(host, { silent: true });
    } catch (err) { notify(err.message); e.currentTarget.checked = !on; }
  };

  host.querySelector('#radarDefaultInterval').onchange = async () => {
    try { await saveGlobal(false); notify('默认检查频率已更新'); } catch (err) { notify(err.message); }
  };

  host.querySelector('#saveRadarGlobal').onclick = async e => {
    const btn = e.currentTarget; btn.disabled = true;
    try {
      await saveGlobal(true);
      await renderSchedulerTab(host, { silent: true });
    } catch (err) { notify(err.message); btn.disabled = false; }
  };

  host.querySelector('#enableStarredRadar').onclick = async e => {
    const btn = e.currentTarget; btn.disabled = true;
    try {
      const res = await req('radar/enable-starred', 'POST', {
        interval_minutes: Number(host.querySelector('#radarDefaultInterval').value),
        auto_analyze: false,
      });
      notify(res.enabled_count ? `已为 ${res.enabled_count} 个星标账号开启定时监控` : '你还没有星标账号，先在「对标账号」点亮 ★ 星标吧');
      await renderSchedulerTab(host, { silent: true });
    } catch (err) { notify(err.message); btn.disabled = false; }
  };

  host.querySelector('#runRadarNow').onclick = async e => {
    const btn = e.currentTarget; btn.disabled = true;
    try {
      await req('radar/run-now', 'POST', {});
      notify('已在后台启动一轮巡检，稍后自动刷新结果');
      setTimeout(() => { if (window.view === 'intel' && intelState.tab === 'scheduler') renderSchedulerTab(host, { silent: true }).catch(() => {}); }, 3000);
    } catch (err) { notify(err.message); }
    finally { btn.disabled = false; }
  };

  host.querySelectorAll('[data-rf]').forEach(btn => {
    btn.onclick = () => {
      intelState.radarFilter = btn.dataset.rf;
      paintSchedulerState(host, state);
    };
  });

  const searchInput = host.querySelector('#radarAccSearch');
  if (searchInput) {
    searchInput.oninput = () => {
      intelState.radarQuery = searchInput.value;
      const listEl = host.querySelector('.radar-cards-list');
      const filtered = targets.filter(matchesFilter);
      listEl.innerHTML = filtered.length ? filtered.map(renderTargetCard).join('') : '<div class="empty"><h3>没有匹配的账号</h3></div>';
      bindCardEvents();
    };
  }

  function bindCardEvents() {
    host.querySelectorAll('[data-radar-row]').forEach(card => {
      const aid = card.dataset.radarRow;
      const saveCard = async (toastMsg = '') => {
        const enabled = card.querySelector('[data-r-enabled]').checked;
        const interval_minutes = Number(card.querySelector('[data-r-interval]').value);
        const auto_analyze = card.querySelector('[data-r-auto]').checked;
        const minInput = card.querySelector('[data-r-minlikes]');
        minInput.disabled = !auto_analyze;
        minInput.closest('.radar-ctrl-chip')?.classList.toggle('is-dim', !auto_analyze);
        const min_likes = Math.max(0, Number(minInput.value || 0));
        card.classList.toggle('is-active', enabled);
        const dot = card.querySelector('.radar-state-dot');
        if (dot) { dot.classList.toggle('is-on', enabled); dot.textContent = enabled ? '盯盘中' : '未开启'; }
        try {
          await req(`radar/targets/${encodeURIComponent(aid)}`, 'POST', { enabled, interval_minutes, auto_analyze, min_likes });
          if (toastMsg) notify(toastMsg);
        } catch (err) {
          notify(err.message);
          renderSchedulerTab(host, { silent: true }).catch(() => {});
        }
      };

      card.querySelector('[data-r-enabled]').onchange = e => {
        saveCard(e.currentTarget.checked ? '已开启该账号自动盯盘' : '已关闭该账号自动盯盘').then(() => {
          renderSchedulerTab(host, { silent: true }).catch(() => {});
        });
      };
      card.querySelector('[data-r-interval]').onchange = () => saveCard('检查频率已保存');
      card.querySelector('[data-r-auto]').onchange = e => saveCard(e.currentTarget.checked ? '已开启新片/起量自动转写' : '已关闭自动转写');
      card.querySelector('[data-r-minlikes]').onchange = () => saveCard('自动转写点赞门槛已保存');
      card.querySelector('[data-r-check]').onclick = async e => {
        const b = e.currentTarget; b.disabled = true; b.textContent = '检查中…';
        try {
          await req('radar/run-now', 'POST', { account_ids: [aid] });
          notify('已触发单账号立即检查，稍后更新结果');
          setTimeout(() => { if (window.view === 'intel' && intelState.tab === 'scheduler') renderSchedulerTab(host, { silent: true }).catch(() => {}); }, 3000);
        } catch (err) { notify(err.message); }
        finally { b.disabled = false; b.textContent = '单检'; }
      };
    });
  }
  bindCardEvents();
}

async function renderSchedulerTab(host, { silent = false } = {}) {
  const cached = intelCache.scheduler;
  if (cached && !silent) {
    paintSchedulerState(host, cached);
  } else if (!silent && !host.querySelector('.radar-studio')) {
    host.innerHTML = '<div class="intel-loading">正在读取自动盯盘配置…</div>';
  }
  const state = await req('radar/state');
  intelCache.scheduler = state;
  if (!host.isConnected || intelState.tab !== 'scheduler') return;
  paintSchedulerState(host, state);
}

export async function showIntel(tab) {
  if (tab === 'sph') {
    if (typeof window.openWxLinkIngest === 'function') {
      window.openWxLinkIngest();
      return;
    }
    tab = 'velocity';
  }
  if (tab) intelState.tab = tab;
  if (!['velocity', 'scheduler'].includes(intelState.tab)) intelState.tab = 'velocity';
  if (typeof window.canLeaveSettings === 'function' && !await window.canLeaveSettings()) return;
  if (typeof window.nav === 'function') window.nav('intel');
  const mainEl = document.getElementById('main');
  if (!mainEl) return;

  const seq = ++intelSwitchSeq;
  const existingShell = mainEl.querySelector('.intel-studio');
  if (!existingShell) {
    mainEl.innerHTML = renderIntelShell(intelState.tab, '<div class="intel-loading">加载中…</div>');
    mainEl.querySelectorAll('[data-intel-tab]').forEach(btn => {
      btn.onclick = () => {
        if (btn.dataset.intelTab === intelState.tab && mainEl.querySelector('#intelTabBody')?.children.length) return;
        showIntel(btn.dataset.intelTab).catch(e => notify(e.message));
      };
    });
  } else {
    existingShell.querySelectorAll('[data-intel-tab]').forEach(btn => {
      const active = btn.dataset.intelTab === intelState.tab;
      btn.classList.toggle('primary', active);
      btn.setAttribute('aria-selected', String(active));
    });
  }

  const body = mainEl.querySelector('#intelTabBody');
  try {
    if (intelState.tab === 'velocity') await renderVelocityTab(body);
    else if (intelState.tab === 'scheduler') await renderSchedulerTab(body);
  } catch (e) {
    if (seq === intelSwitchSeq && body?.isConnected) {
      body.innerHTML = `<div class="notice">${esc(e.message)}</div>`;
    }
  }
}

export async function mountAccountProfile(accountId) {
  if (!accountId) return;
  const detail = document.querySelector('#main .split-detail');
  if (!detail) return;
  const existing = detail.querySelector('.account-profile-card');
  if (existing && existing.dataset.profileAccount === accountId) return;
  if (existing) existing.remove();

  const host = document.createElement('details');
  host.className = 'account-profile-card';
  host.dataset.profileAccount = accountId;
  host.innerHTML = `<summary><span class="intel-heading-with-icon">${ico('chart')}<span>变现与排期画像</span></span><small>正在汇总近 30 天数据…</small></summary>`;
  const anchor = detail.querySelector('.refresh-feedback') || detail.querySelector('.split-detail-head');
  if (anchor) anchor.after(host);
  else detail.prepend(host);

  try {
    const p = await req(`library/accounts/${encodeURIComponent(accountId)}/profile?days=30`);
    if (!host.isConnected || host.dataset.profileAccount !== accountId) return;
    const ov = p.overview || {};
    const mo = p.monetization || {};
    const sc = p.schedule || {};
    const maxSlot = Math.max(1, ...(sc.slots || []).map(s => s.count || 0));
    const maxWd = Math.max(1, ...(sc.weekdays || []).map(w => w.count || 0));

    host.innerHTML = `
      <summary>
        <div class="profile-summary-left">
          <strong class="intel-heading-with-icon">${ico('chart')}<span>变现与排期画像</span></strong>
          <span class="badge">${esc(p.scope_label || '近 30 天')}</span>
          <span class="profile-kpi-pill">带货率 <b>${mo.commerce_rate}%</b>${mo.hard_proof_count ? `（实锤 ${mo.hard_proof_count}）` : ''}</span>
          <span class="profile-kpi-pill">中位赞 <b>${num(Math.round(ov.median_likes || 0))}</b></span>
          <span class="profile-kpi-pill">爆发率 <b>${ov.breakout_rate}%</b></span>
          <span class="profile-kpi-pill">高频时段 <b>${esc(sc.peak_slot)}</b></span>
        </div>
        <span class="profile-expand-hint">展开详情 ▾</span>
      </summary>
      <div class="profile-grid">
        <div class="profile-panel">
          <h3 class="intel-heading-with-icon">${ico('bag')}<span>变现与带货画像</span></h3>
          <p class="profile-cadence">${esc(mo.cadence_summary || '')}</p>
          <div class="profile-metrics-row">
            <div><small>已核验 / 疑似带货</small><strong>${mo.checked_count} / ${mo.suspected_count}</strong></div>
            <div><small>平均藏赞比</small><strong>${pct(ov.avg_collect_ratio)}</strong></div>
            <div><small>平均转赞比</small><strong>${pct(ov.avg_share_ratio)}</strong></div>
          </div>
          ${(mo.pitch_styles || []).length ? `<div class="profile-chips">${mo.pitch_styles.map(x => `<span class="badge">${esc(x.label)} · ${x.count}</span>`).join('')}</div>` : ''}
          ${(mo.top_products || []).length ? `<div class="profile-subblock"><small>主推品类 / 关键词</small><div class="profile-chips">${mo.top_products.map(x => `<span class="badge badge-commerce">${esc(x.name)} (${x.count})</span>`).join('')}</div></div>` : ''}
          ${(mo.lead_channels || []).length ? `<div class="profile-subblock"><small>挂车 / 引流路径</small><div class="profile-chips">${mo.lead_channels.map(x => `<span class="signal-pill is-proof">${esc(x.label)} · ${x.count}</span>`).join('')}</div></div>` : ''}
        </div>
        <div class="profile-panel">
          <h3 class="intel-heading-with-icon">${ico('calendar')}<span>排期与时段规律</span></h3>
          <p class="profile-cadence">${sc.avg_interval_days ? `平均每 <strong>${sc.avg_interval_days} 天</strong>发 1 条` : '发布频率样本不足'} · 最佳表现时段：<strong>${esc(sc.best_perf_slot)}</strong></p>
          <div class="profile-bars">
            ${(sc.slots || []).map(s => `<div class="profile-bar-row"><span>${esc(s.label)}</span><div class="profile-bar-track"><i style="width:${Math.round((s.count / maxSlot) * 100)}%"></i></div><em>${s.count} 条 · 赞中位 ${num(Math.round(s.median_likes || 0))}</em></div>`).join('')}
          </div>
          <div class="profile-weekdays">
            ${(sc.weekdays || []).map(w => `<div class="profile-wd"><span>${esc(w.label)}</span><div class="profile-wd-bar"><i style="height:${Math.round((w.count / maxWd) * 100)}%"></i></div><small>${w.count}</small></div>`).join('')}
          </div>
        </div>
      </div>`;
  } catch {
    host.remove();
  }
}

export async function mountMcpSettings(settingsEl) {
  if (!settingsEl || settingsEl.querySelector('.mcp-settings-panel')) return;
  const sec = document.createElement('section');
  sec.className = 'mcp-settings-panel';
  sec.innerHTML = '<h2>本地 MCP Server（接入 AI Agent）</h2><p>正在读取 MCP 配置…</p>';
  settingsEl.append(sec);
  try {
    const cfg = await req('mcp/config');
    sec.innerHTML = `
      <div class="mcp-head">
        <div>
          <h2>本地 MCP Server（接入 AI Agent）</h2>
          <small>将本地 SQLite 对标库、FTS5 逐字稿、增速黑马雷达、账号画像与短链入库能力直接暴露给 Claude Code / Cursor / Codex / Antigravity。</small>
        </div>
        <button type="button" id="copyMcpConfigBtn" class="primary">复制 MCP 配置 JSON</button>
      </div>
      <div class="profile-chips mcp-tools-list">${(cfg.tools || []).map(t => `<span class="badge" title="${esc(t.desc)}">${esc(t.name)}</span>`).join('')}</div>
      <pre class="mcp-json-code"><code>${esc(cfg.claude_cursor_json || '')}</code></pre>`;
    sec.querySelector('#copyMcpConfigBtn').onclick = () => {
      if (typeof window.copyPlainText === 'function') {
        window.copyPlainText(cfg.claude_cursor_json, 'MCP 配置 JSON');
      } else if (navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(cfg.claude_cursor_json).then(() => notify('已复制 MCP 配置 JSON'));
      }
    };
  } catch (err) {
    sec.innerHTML = `<h2>本地 MCP Server</h2><small>${esc(err.message)}</small>`;
  }
}
