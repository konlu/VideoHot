const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  try {
    const page = await browser.newPage({ viewport: { width: 1500, height: 920 } });
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));

    let accounts = [
      { id: 'a1', name: '策山读书', platform: 'channels', category: '人物故事', count: 155, new_count: 0, starred: false },
      { id: 'a2', name: '通史观人物', platform: 'channels', category: '人物故事', count: 125, new_count: 1, starred: false },
      { id: 'a3', name: '大女主成长笔记', platform: 'douyin', category: '个人认知', count: 200, new_count: 0, starred: false },
    ];
    let jobs = [{ id: 'j1', account_id: 'a1', account: '策山读书', status: 'done', done: 1, total: 1, saved: ['w1'], notes: [], errors: [] }];
    const setupCalls = [];

    await page.route('**/api/library/accounts', r => r.fulfill({ json: { items: accounts } }));
    await page.route('**/api/library/accounts/*/star', r => {
      const id = r.request().url().split('/').slice(-2)[0];
      const body = r.request().postDataJSON();
      accounts = accounts.map(a => a.id === id ? { ...a, starred: !!body.starred } : a);
      accounts.sort((a, b) => (b.starred ? 1 : 0) - (a.starred ? 1 : 0));
      return r.fulfill({ json: { ok: true, starred: !!body.starred } });
    });
    await page.route('**/api/library/accounts/*/seen', r => r.fulfill({ json: { ok: true } }));
    await page.route('**/api/library/jobs', r => r.fulfill({ json: { items: jobs } }));
    await page.route('**/api/library/settings', r => r.fulfill({ json: { vault: 'C:/Vault', has_cookie: true, wx_api: 'http://127.0.0.1:2025', has_token: false } }));
    await page.route('**/api/config', r => r.fulfill({ json: { provider: 'deepseek', model: 'deepseek-v4-flash', base_url: 'https://api.deepseek.com', has_key: true } }));
    await page.route('**/api/health', r => r.fulfill({
      json: {
        ok: true, ready_count: 4, total_count: 6,
        items: [
          { key: 'ffmpeg', label: 'FFmpeg 音视频引擎', status: 'error', summary: '未检测到 ffmpeg', hint: '' },
          { key: 'asr', label: '本地离线转写（ASR）', status: 'ok', summary: '就绪', hint: '' },
          { key: 'douyin', label: '抖音采集', status: 'warn', summary: '缺少 F2', hint: '', has_runtime: false, has_cookie: false },
          { key: 'channels', label: '微信视频号助手', status: 'ok', summary: '已连接', hint: '' },
          { key: 'llm', label: '带货识别大模型', status: 'ok', summary: '已配置', hint: '' },
          { key: 'vault', label: 'Obsidian 知识库目录', status: 'ok', summary: '目录可写', hint: '' },
        ],
      },
    }));
    await page.route('**/api/setup/status', r => r.fulfill({ json: { ok: true, running: false, logs: [], results: {} } }));
    await page.route('**/api/setup/run', r => {
      setupCalls.push(r.request().postDataJSON());
      return r.fulfill({ json: { ok: true, started: true, running: false, logs: ['done'] } });
    });
    await page.route(/\/api\/library\/accounts\/a1\/works\?/, r => r.fulfill({
      json: {
        account: accounts.find(a => a.id === 'a1'),
        total: 2, page: 1,
        items: [
          { id: 'w1', account_id: 'a1', title: '视频号有本地视频作品', url: '', likes: 17502, collects: 16002, is_video: true, has_transcript: true, has_media: true },
          { id: 'w2', account_id: 'a1', title: '视频号未下载作品', url: '', likes: 76902, collects: 57802, is_video: true, has_transcript: false, has_media: false },
        ],
      },
    }));
    await page.route(/\/api\/library\/accounts\/a3\/works\?/, r => r.fulfill({
      json: {
        account: accounts.find(a => a.id === 'a3'),
        total: 1, page: 1,
        items: [
          { id: 'd1', account_id: 'a3', title: '抖音有直链作品', url: 'https://www.douyin.com/video/12345', likes: 900, collects: 300, is_video: true },
        ],
      },
    }));

    const url = process.argv[2] || process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:7801';
    await page.goto(url, { waitUntil: 'networkidle' });

    // 1. No duplicate #queueStatus when jobs are finished
    assert.equal(await page.locator('#queueStatus').isVisible(), false, '#queueStatus must be hidden when idle');

    // 2. Star account a3 -> pins to very top of account rail
    await page.locator('[data-star-account="a3"]').click({ force: true });
    await page.waitForFunction(() => document.querySelector('[data-split-account]')?.dataset.splitAccount === 'a3');

    // 3. Narrow rail (210px) consistent left-aligned metadata across rows with & without new_count
    const handle = page.locator('[data-rail-resize="accounts"]');
    const box = await handle.boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + 40);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width / 2 - 180, box.y + 40, { steps: 10 });
    await page.mouse.up();
    await page.waitForTimeout(120);
    const railCheck = await page.evaluate(() => {
      const rows = [...document.querySelectorAll('.split-account-row')];
      const emLefts = rows.map(r => Math.round(r.querySelector('em').getBoundingClientRect().left));
      return {
        spread: Math.max(...emLefts) - Math.min(...emLefts),
        starVisible: getComputedStyle(rows[0].querySelector('.account-star-trigger')).display !== 'none',
      };
    });
    assert.ok(railCheck.spread <= 2, `Narrow rail em left alignment should match across rows, got spread=${railCheck.spread}`);
    assert.equal(railCheck.starVisible, false, 'Star button should collapse cleanly on narrow rail');
    // Double-click handle resets width to 304px
    await handle.dblclick();
    await page.waitForTimeout(100);

    // 4. Daylight mode crisp typography on works table (Image #5 fix) + work source links (Image #8)
    await page.locator('#themeToggle').click();
    await page.locator('[data-split-account="a1"]').click();
    await page.locator('.work-title').first().waitFor();
    const colors = await page.evaluate(() => ({
      title: getComputedStyle(document.querySelector('.work-title')).color,
      num: getComputedStyle(document.querySelector('tbody td:nth-child(4)')).color,
    }));
    assert.equal(colors.title, 'rgb(15, 23, 42)', 'Daylight work title must be dark crisp slate ink');
    assert.equal(colors.num, 'rgb(30, 41, 59)', 'Daylight table numbers must be dark readable ink');
    assert.equal(await page.locator('[data-preview-work="w1"]').count(), 1, 'Channels work with media shows preview button');
    assert.equal(await page.locator('[data-copy-text]').count(), 3, 'Copy buttons present for channels works');

    // Douyin work shows direct link + copy link
    await page.locator('[data-split-account="a3"]').click();
    await page.locator('.work-jump-link').waitFor();
    assert.match(await page.locator('.work-jump-link').getAttribute('href'), /douyin\.com\/video\/12345/);

    // 5. Settings One-Click Environment Auto-Setup button (Image #3)
    await page.locator('[data-settings-nav]').click();
    await page.locator('#healthAutoSetupBtn').waitFor();
    await page.locator('#healthAutoSetupBtn').click();
    await page.waitForTimeout(150);
    assert.equal(setupCalls.length, 1);
    assert.deepEqual(setupCalls[0].targets, ['ffmpeg', 'douyin']);

    await page.locator('#themeToggle').click(); // restore dark default
    assert.deepEqual(errors, []);
    console.log('PASS: star pin, dedup nav badge, narrow rail alignment, Daylight table contrast, work jump/preview/copy, 1-click env setup');
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exit(1); });
