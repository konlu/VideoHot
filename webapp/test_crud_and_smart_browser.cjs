const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  try {
    const page = await browser.newPage({ viewport: { width: 1500, height: 920 } });
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));

    let accounts = [
      { id: 'a1', name: '明诚读史人物观察室超长账号名', platform: 'channels', category: '历史人物', count: 374, new_count: 216 },
      { id: 'a2', name: '认知进化论', platform: 'douyin', category: '认知成长', count: 128, new_count: 3, source: 'https://www.douyin.com/user/MS4wLjABAAAA_demo' },
    ];
    const works = [
      { id: 'w1', account_id: 'a1', title: '测试视频一', is_video: true, likes: 1200, collects: 800, comments: 50, shares: 30 },
    ];
    const refreshCalls = [], analyzeCalls = [], deletedIds = [], patched = [];

    await page.route('**/api/library/accounts', r => {
      if (r.request().method() === 'GET') return r.fulfill({ json: { items: accounts } });
      return r.fulfill({ json: { ok: true, id: 'a3' } });
    });
    await page.route('**/api/library/accounts/*', r => {
      const m = r.request().method(), id = r.request().url().split('/').pop();
      if (m === 'PATCH') {
        const body = r.request().postDataJSON();
        patched.push({ id, ...body });
        accounts = accounts.map(a => a.id === id ? { ...a, name: body.name, category: body.category } : a);
        return r.fulfill({ json: { ok: true } });
      }
      if (m === 'DELETE') {
        deletedIds.push(id);
        accounts = accounts.filter(a => a.id !== id);
        return r.fulfill({ json: { ok: true } });
      }
      return r.continue();
    });
    await page.route('**/api/library/accounts/*/refresh', r => {
      refreshCalls.push(r.request().postDataJSON());
      return r.fulfill({ json: { ok: true } });
    });
    await page.route('**/api/library/accounts/*/seen', r => r.fulfill({ json: { ok: true } }));
    await page.route('**/api/library/accounts/*/analyze', r => {
      analyzeCalls.push(r.request().postDataJSON());
      return r.fulfill({ json: { ok: true, id: 'job1' } });
    });
    await page.route('**/api/library/jobs', r => r.fulfill({ json: { items: [] } }));
    await page.route('**/api/library/capabilities', r => r.fulfill({ json: { analysis_modes: ['smart', 'text', 'video', 'transcript'], task_queue: true, project_storage: true, smart_mode: true, process_pending: true } }));
    await page.route(/\/api\/library\/(?:accounts\/[^/]+\/)?works\?/, r => r.fulfill({ json: { account: accounts[0], total: 1, items: works, page: 1 } }));

    await page.goto(process.argv[2] || process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:7801');
    await page.locator('#accountSearch').waitFor();

    // 1. Account rail instant search
    await page.locator('#accountSearch').fill('认知');
    assert.equal(await page.locator('[data-split-account]').count(), 1);
    await page.locator('#accountSearch').fill('');
    assert.equal(await page.locator('[data-split-account]').count(), 2);

    // 2. Context menu edit + delete (cancel then confirm)
    await page.locator('[data-account-menu="a2"]').click();
    await page.getByRole('menuitem', { name: '编辑名称与分类' }).click();
    await page.locator('#accountName').fill('认知进化论Pro');
    await page.locator('#addDialog button[type="submit"]').click();
    await page.waitForFunction(() => document.querySelector('[data-split-account="a2"] strong')?.textContent === '认知进化论Pro');
    assert.equal(patched[0].name, '认知进化论Pro');

    await page.locator('[data-account-menu="a2"]').click();
    await page.getByRole('menuitem', { name: '删除账号' }).click();
    await page.locator('.confirm-dialog button[value="cancel"]').click();
    assert.equal(deletedIds.length, 0);

    await page.locator('[data-account-menu="a2"]').click();
    await page.getByRole('menuitem', { name: '删除账号' }).click();
    await page.locator('.confirm-dialog button[value="accept"]').click();
    await page.waitForFunction(() => document.querySelectorAll('[data-split-account]').length === 1);
    assert.deepEqual(deletedIds, ['a2']);

    // 3. Single primary work action in floating selection dock (mode select hidden)
    await page.locator('[data-split-account="a1"]').click();
    await page.locator('[data-work="w1"]').check();
    assert.equal(await page.locator('#selection .select-shell').isVisible(), false, 'Mode dropdown must be hidden');
    assert.equal(await page.locator('#analyzeButton').innerText(), '获取逐字稿并识别带货');
    await page.locator('#analyzeButton').click();
    await page.waitForFunction(() => document.querySelector('#toast').textContent.includes('已加入处理队列'));
    assert.equal(analyzeCalls[0].mode, 'smart');

    // 4. Narrow rail (210px) zero overlap WITH the new ⋯ menu button
    const handle = page.locator('[data-rail-resize="accounts"]');
    const box = await handle.boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + 30);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width / 2 - 180, box.y + 30, { steps: 10 });
    await page.mouse.up();
    await page.waitForTimeout(120);
    const narrowCheck = await page.evaluate(() => {
      const rail = document.querySelector('.split-accounts').getBoundingClientRect();
      const row = document.querySelector('.split-account-row');
      const small = row.querySelector('small').getBoundingClientRect();
      const em = row.querySelector('em').getBoundingClientRect();
      const menu = row.querySelector('.account-menu-trigger').getBoundingClientRect();
      const overlap = (a, b) => (Math.min(a.right, b.right) - Math.max(a.left, b.left)) > 0.5 && (Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top)) > 0.5;
      return { width: Math.round(rail.width), smallEm: overlap(small, em), emMenu: overlap(em, menu), overflow: menu.right > rail.right + 1 };
    });
    assert.equal(narrowCheck.width, 210);
    assert.equal(narrowCheck.smallEm, false);
    assert.equal(narrowCheck.emMenu, false);
    assert.equal(narrowCheck.overflow, false);

    // 5. Mobile 390x844 zero horizontal overflow
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(150);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), true);
    assert.deepEqual(errors, []);
    console.log('PASS: Phase 2 CRUD, smart single-action, narrow 210px menu fit, mobile fit');
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exit(1); });
