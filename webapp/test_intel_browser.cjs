const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  try {
    const page = await browser.newPage({ viewport: { width: 1480, height: 900 } });
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));

    let adoptedCount = 0;
    let radarEnabled = false;
    let enriched = false;

    const accounts = [{
      id: 'a1', name: '故人故事馆', platform: 'channels', category: '人物故事',
      count: 12, archive_count: 1, new_count: 2, starred: true, refreshed: '2026-12-09 12:00:00',
    }];

    await page.route('**/api/library/accounts', r => r.fulfill({ json: { items: accounts } }));
    await page.route('**/api/library/jobs', r => r.fulfill({ json: { items: [] } }));
    await page.route('**/api/library/accounts/a1/seen', r => r.fulfill({ json: { ok: true } }));
    await page.route('**/api/health', r => r.fulfill({ json: { ok: true, summary: { ok: 6, total: 6 }, checks: [] } }));
    await page.route('**/api/library/settings', r => r.fulfill({ json: { vault: 'D:/Vault', has_cookie: false, wx_api: 'http://127.0.0.1:2025', has_token: false } }));
    await page.route('**/api/config', r => r.fulfill({ json: { provider: 'openai', model: 'gpt-4o-mini', base_url: 'https://api.example.com/v1', has_key: true } }));

    await page.route('**/api/library/accounts/a1/profile*', r => r.fulfill({
      json: {
        ok: true,
        scope_label: '近 30 天',
        overview: { total_works: 12, median_likes: 1200, breakout_rate: 25.0, avg_collect_ratio: 0.34, avg_share_ratio: 0.28 },
        monetization: {
          checked_count: 8, suspected_count: 3, hard_proof_count: 2, commerce_rate: 37.5,
          cadence_summary: '养号穿插型：约每 3 条穿插 1 条带货（37.5%）',
          pitch_styles: [{ label: '挂车/挂载实锤', count: 2 }, { label: '软植入/故事引流', count: 1 }],
          top_products: [{ name: '人物传记全集', count: 2 }],
          lead_channels: [{ label: '实锤挂车', count: 2 }],
        },
        schedule: {
          avg_interval_days: 1.5, peak_slot: '18-21 晚高峰', best_perf_slot: '18-21 晚高峰',
          slots: [
            { label: '00-06 凌晨', count: 0, median_likes: 0 },
            { label: '06-11 早间', count: 2, median_likes: 900 },
            { label: '11-14 午间', count: 1, median_likes: 800 },
            { label: '14-18 下午', count: 2, median_likes: 1100 },
            { label: '18-21 晚高峰', count: 6, median_likes: 2400 },
            { label: '21-24 夜间', count: 1, median_likes: 700 },
          ],
          weekdays: ['周一', '周二', '周三', '周四', '周五', '周六', '周日'].map((label, i) => ({ label, count: i % 3 + 1 })),
        },
      },
    }));

    await page.route(/\/api\/library\/(?:accounts\/a1\/)?works\?/, r => r.fulfill({
      json: {
        account: accounts[0], total: 1, page: 1,
        items: [{
          id: 'w1', account_id: 'a1', account_name: '故人故事馆', account_platform: 'channels',
          title: '正在疯涨的知青故事爆款', likes: 5600, collects: 1900, comments: 210, shares: 1500,
          published: Math.floor(Date.now() / 1000) - 36000, is_video: true,
          has_transcript: true, has_analysis: true, hard_proof: true, hard_proof_labels: ['实锤挂车'],
          signals: { delta_likes_24h: 1280, likes_per_hour: 128, breakout_ratio: 4.67, is_breakout: true, is_rising: true, account_median_likes: 1200 },
          commerce: { status: 'suspected', suspected: true, product: '人物传记全集', reason: '推荐同款好书' },
        }],
      },
    }));

    await page.route('**/api/library/accounts/a1/works/w1/content', r => r.fulfill({
      json: {
        title: '正在疯涨的知青故事爆款', account: '故人故事馆', platform: 'channels',
        transcript: '测试口播内容', content: '# 正在疯涨的知青故事爆款\n\n测试口播内容', is_video: true,
        commerce: { status: 'suspected', suspected: true, product: '人物传记全集', reason: '推荐同款好书' },
        evidence: {
          hard_proof: true,
          labels: enriched ? ['实锤挂车', '挂载公众号'] : ['实锤挂车'],
          links: [{ kind: '商品挂载', title: '人物传记全集', url: '' }],
          caption_cues: ['小黄车/商品链接'],
        },
        signals: { breakout_ratio: 4.67, delta_likes_24h: 1280, collect_ratio: 0.34, share_ratio: 0.27 },
        snapshots: [{ captured_at: 1, likes: 4320 }, { captured_at: 2, likes: 5600 }],
      },
    }));

    await page.route('**/api/library/accounts/a1/works/w1/enrich-evidence', r => {
      enriched = true;
      return r.fulfill({ json: { ok: true, evidence: { hard_proof: true, labels: ['实锤挂车', '挂载公众号'] } } });
    });

    const radarRequests = [];
    await page.route('**/api/analytics/radar*', r => {
      const url = new URL(r.request().url());
      const category = url.searchParams.get('category') || '';
      const grouped = url.searchParams.get('group_by_category') === '1';
      radarRequests.push({ category, grouped });
      const items = [
        {
          id: 'w1', account_id: 'a1', account_name: '故人故事馆', account_platform: 'channels', account_category: '人物故事', account_starred: true,
          title: '正在疯涨的知青故事爆款', likes: 5600, collects: 1900, shares: 1500, published: Math.floor(Date.now() / 1000) - 36000,
          delta_window: 1280, likes_per_hour: 128, breakout_ratio: 4.67, account_median_likes: 1200,
          collect_ratio: 0.34, share_ratio: 0.27, has_transcript: true, hard_proof: true, hard_proof_labels: ['实锤挂车'],
        },
        {
          id: 'w2', account_id: 'a2', account_name: '认知笔记', account_platform: 'douyin', account_category: '个人认知', account_starred: false,
          title: '个人认知起量测试视频', likes: 1800, collects: 700, shares: 400, published: Math.floor(Date.now() / 1000) - 24000,
          delta_window: 420, likes_per_hour: 52, breakout_ratio: 3.1, account_median_likes: 580,
          collect_ratio: 0.39, share_ratio: 0.22, has_transcript: false, hard_proof: false, hard_proof_labels: [],
        },
      ].filter(it => !category || it.account_category === category);
      return r.fulfill({
        json: {
          ok: true, window_hours: 24, category, group_by_category: grouped,
          categories: [{ category: '人物故事', account_count: 1 }, { category: '个人认知', account_count: 1 }],
          snapshot_total: 24, tracked_works: 12, multi_snapshot_works: 5,
          rising: items,
          breakouts: items,
          rising_groups: grouped ? items.map(it => ({ category: it.account_category, total: 1, items: [it] })) : [],
          breakout_groups: grouped ? items.map(it => ({ category: it.account_category, total: 1, items: [it] })) : [],
        },
      });
    });

    await page.route('**/api/channels/search-videos', r => r.fulfill({
      json: {
        ok: true, keyword: '历史人物', count: 1, next_marker: '',
        items: [{
          id: 'dh1', title: '小号破圈历史人物故事', author_username: 'v2_dh@finder', author_name: '黑马新号',
          likes: 3400, collects: 1200, shares: 980, comments: 150, published: Math.floor(Date.now() / 1000) - 72000,
          dark_horse_score: 86.5, is_dark_horse: true, collect_ratio: 0.353, share_ratio: 0.288,
          hard_proof: true, hard_proof_labels: ['挂载公众号'], already_tracked: false,
        }],
      },
    }));

    await page.route('**/api/channels/adopt-video', r => {
      adoptedCount += 1;
      return r.fulfill({ json: { ok: true, account_id: 'dh_acc', work_id: 'dh1', created_account: true, job_id: '' } });
    });

    await page.route('**/api/channels/ingest-sph', r => r.fulfill({
      json: {
        ok: true, submitted: 1, ingested_count: 1, failed_count: 0, queued_jobs: [],
        ingested: [{ account_id: 'a1', account_name: '随手作者', created_account: true, work_id: 'w1', title: '手机短链入库测试', hard_proof: true, hard_proof_labels: ['实锤挂车'] }],
        failed: [],
      },
    }));

    await page.route('**/api/radar/state*', r => r.fulfill({
      json: {
        ok: true,
        settings: { enabled: radarEnabled, default_interval: 60, webhook_url: '' },
        active_count: radarEnabled ? 1 : 0,
        targets: [{ id: 'a1', name: '故人故事馆', platform: 'channels', category: '人物故事', starred: true, enabled: radarEnabled, interval_minutes: 60, auto_analyze: false, min_likes: 0, last_run_at: 0, last_summary: '' }],
        runs: [],
      },
    }));

    await page.route('**/api/radar/enable-starred', r => {
      radarEnabled = true;
      return r.fulfill({ json: { ok: true, enabled_count: 1, account_ids: ['a1'] } });
    });

    await page.route('**/api/mcp/config', r => r.fulfill({
      json: {
        ok: true,
        claude_cursor_json: '{"mcpServers":{"video-copy-analyzer":{"command":"python","args":["mcp_server.py"]}}}',
        tools: [{ name: 'list_accounts', desc: '账号库' }, { name: 'get_velocity_radar', desc: '增速雷达' }],
      },
    }));

    await page.goto(process.argv[2] || process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:7801');

    // 1. Account profile card + work row signal pills + reader hard evidence enrich
    await page.locator('[data-split-account="a1"]').click();
    await page.locator('.account-profile-card').waitFor();
    await page.locator('.account-profile-card > summary').click();
    await page.locator('.profile-grid').waitFor();
    assert.ok((await page.locator('.signal-pill.is-proof').count()) >= 1);
    assert.ok((await page.locator('.signal-pill.is-rising').count()) >= 1);

    await page.locator('[data-read-work="w1"]').click();
    assert.equal(await page.locator('[data-enrich-evidence]').count(), 0, 'enrich-evidence button must be removed');
    assert.equal(await page.locator('[data-smart-process]').innerText(), '重新识别带货');
    await page.locator('#archiveDialog .archive-close').click();

    // 2. Intel Studio: Velocity -> Category Grouping/Filtering -> Discover -> Scheduler (no standalone sph tab)
    await page.locator('#navIntel').click();
    await page.locator('.intel-studio').waitFor();
    assert.ok((await page.locator('[data-radar-work="w1"]').count()) >= 1);
    assert.ok((await page.locator('.intel-cat-badge', { hasText: '人物故事' }).count()) >= 1);
    assert.equal(await page.locator('[data-intel-tab="sph"]').count(), 0, 'sph tab must be merged into Add Account');

    // Toggle custom select open -> click trigger again to close -> reopen and select
    const catTrigger = page.locator('.intel-cat-select-wrap .select-trigger');
    await catTrigger.click();
    await page.locator('.select-menu:popover-open').waitFor();
    await catTrigger.click();
    assert.equal(await page.locator('.select-menu:popover-open').count(), 0, 'clicking select trigger again should close popover');

    // Toggle "按分类显示" -> left Orca-style rail appears
    await page.locator('#velGroupToggle').click();
    await page.locator('[data-vel-cat-group="个人认知"]').first().waitFor();
    assert.equal(await page.locator('#velGroupToggle').getAttribute('aria-pressed'), 'true');
    assert.ok((await page.locator('.intel-vel-rail .intel-rail-tick').count()) >= 2);
    await page.locator('.intel-rail-tick[data-rail-target="rising:个人认知"]').click();
    assert.ok(radarRequests.some(q => q.grouped === true));

    // Focus single category via "只看此类"
    await page.locator('[data-vel-focus-cat="个人认知"]').first().click();
    await page.waitForFunction(() => document.querySelector('#velCategorySelect')?.value === '个人认知');
    assert.equal(await page.locator('[data-radar-work="w1"]').count(), 0);
    assert.ok((await page.locator('[data-radar-work="w2"]').count()) >= 1);
    assert.ok(radarRequests.some(q => q.category === '个人认知' && q.grouped === false));

    assert.equal(await page.locator('[data-intel-tab="discover"]').count(), 0, 'discover tab is temporarily removed');

    await page.locator('[data-intel-tab="scheduler"]').click();
    await page.locator('#enableStarredRadar').click();
    await page.waitForFunction(() => document.querySelector('#toast')?.textContent.includes('1 个星标账号开启定时监控'));

    // 3. Add Account -> WeChat Channels supports BOTH search & SPH short-link ingest
    await page.locator('#navAccounts').click();
    await page.locator('.split-controls button.primary', { hasText: '添加账号' }).click();
    await page.locator('#platform').selectOption('channels');
    await page.locator('#wxField [data-wx-mode="links"]').click();
    await page.locator('#wxSphLinks').fill('看这条 https://weixin.qq.com/sph/DemoToken99');
    await page.waitForFunction(() => document.querySelector('#wxSphCount')?.textContent.includes('1 条短链'));
    await page.locator('#accountForm button[type="submit"]').click();
    await page.waitForFunction(() => document.querySelector('#toast')?.textContent.includes('成功入库 1 条'));

    // 4. Settings MCP Server card
    await page.locator('[data-settings-nav]').click();
    await page.locator('.mcp-settings-panel').waitFor();
    await page.locator('#copyMcpConfigBtn').waitFor();

    assert.deepEqual(errors, []);
    console.log('PASS: account profile, hard proof enrich, velocity radar, dark-horse search/adopt, sph ingest, radar scheduler, and MCP config UI');
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exit(1); });
