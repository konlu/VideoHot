const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  try {
    const page = await browser.newPage({ viewport: { width: 1480, height: 900 } });
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));

    const accounts = [{ id: 'a1', name: '故人故事馆', platform: 'channels', category: '人物故事', count: 7 }];
    const works = Array.from({ length: 7 }, (_, i) => ({
      id: `w${i + 1}`,
      account_id: 'a1',
      title: `第${i + 1}条测试作品标题_${i === 1 ? '二十二年前工地上的一命换一命' : '普通故事内容'}`,
      is_video: true,
      likes: 1000 - i * 50,
      has_transcript: true,
      has_analysis: true,
      has_media: i === 0,
      commerce: i === 0
        ? { status: 'suspected', suspected: true, product: '好物推荐', reason: '引导下单' }
        : { status: 'no_signal', suspected: false, reason: '纯故事分享' },
    }));
    const job = {
      id: 'j_batch_1',
      account_id: 'a1',
      account: '故人故事馆',
      mode: 'smart',
      destination: 'project',
      status: 'done',
      done: 7,
      total: 7,
      saved: works.map(w => w.id),
      notes: [],
      errors: [],
      started_at: Date.now() / 1000 - 40,
      finished_at: Date.now() / 1000 - 3,
      items_detail: works.map(w => ({
        id: w.id,
        title: w.title,
        status: 'done',
        stage: '已完成',
        error: '',
        has_transcript: true,
        commerce: w.commerce,
        has_media: w.has_media,
      })),
    };

    let jobsList = [job];
    await page.route('**/api/library/accounts', r => r.fulfill({ json: { items: accounts } }));
    await page.route('**/api/library/accounts/a1/seen', r => r.fulfill({ json: { ok: true } }));
    await page.route('**/api/library/jobs/clear-completed', r => {
      const prev = jobsList.length;
      jobsList = jobsList.filter(j => j.status !== 'done');
      return r.fulfill({ json: { ok: true, count: prev - jobsList.length } });
    });
    await page.route('**/api/library/jobs', r => r.fulfill({ json: { items: jobsList } }));
    await page.route(/\/api\/library\/(?:accounts\/a1\/)?works\?/, r => r.fulfill({
      json: { account: accounts[0], total: works.length, page: 1, items: works },
    }));

    const url = process.argv[2] || process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:7801';
    await page.goto(url, { waitUntil: 'networkidle' });

    // 1. Theme toggle: Dark -> Light -> Reload persistence -> Dark
    assert.notEqual(await page.evaluate(() => document.documentElement.dataset.theme), 'light');
    await page.locator('#themeToggle').click();
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'light');
    assert.equal(await page.evaluate(() => getComputedStyle(document.body).backgroundColor), 'rgb(243, 246, 251)');
    assert.match(await page.locator('#themeToggle').innerText(), /夜间/);
    await page.reload({ waitUntil: 'networkidle' });
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'light');
    await page.locator('#themeToggle').click();
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'dark');

    // 2. Jobs page itemized details & collapse >5 items
    await page.locator('#navJobs').click();
    await page.locator('.job-items-panel').waitFor();
    assert.equal(await page.locator('.job-items-list > .job-item-row').count(), 7);
    assert.equal(await page.locator('.job-items-more').count(), 1);
    assert.equal(await page.locator('.job-items-legacy').count(), 0);
    assert.match(await page.locator('.job-items-panel').innerText(), /疑似带货 1 条/);

    // 3. Jump directly from job item row to account works table with focus flash
    await page.locator('[data-jump-work="w2"]').click();
    await page.locator('tr.work-focus-row').waitFor();
    assert.equal(await page.locator('tr.work-focus-row [data-work="w2"]').count(), 1);

    // 4. Jump from job header account link
    await page.locator('#navJobs').click();
    await page.locator('.job-account-link').waitFor();
    await page.locator('.job-account-link').click();
    await page.locator('tbody tr').first().waitFor();

    // 5. Clear completed jobs from jobs header
    await page.locator('#navJobs').click();
    await page.locator('#clearCompletedJobs').waitFor();
    assert.equal(await page.locator('.job-remove-btn').count(), 1);
    assert.match(await page.locator('#clearCompletedJobs').innerText(), /清除已完成 \(1\)/);
    await page.locator('#clearCompletedJobs').click();
    await page.locator('.confirm-dialog [value="accept"]').click();
    await page.waitForFunction(() => document.querySelectorAll('.job').length === 0);
    assert.equal(await page.locator('#clearCompletedJobs').isDisabled(), true);

    assert.deepEqual(errors, []);
    console.log('PASS: itemized jobs UI, clear completed, direct work/account jump, Day/Night theme toggle & reload persistence');
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exit(1); });
