const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  try {
    const page = await browser.newPage({ viewport: { width: 1480, height: 900 } });
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));

    const reveals = [];
    const singleDeletes = [];
    const batchDeletes = [];
    const cleanups = [];
    let hasMedia = true;

    const accounts = [{ id: 'a1', name: '媒体清理测试号', platform: 'channels', category: '历史', count: 1 }];
    await page.route('**/api/library/accounts', r => r.fulfill({ json: { items: accounts } }));
    await page.route('**/api/library/jobs', r => r.fulfill({ json: { items: [] } }));
    await page.route('**/api/library/accounts/a1/seen', r => r.fulfill({ json: { ok: true } }));
    await page.route('**/api/library/accounts/a1/works/w1/reveal-media', r => {
      reveals.push('w1');
      return r.fulfill({ json: { ok: true, path: 'C:/demo/video.mp4' } });
    });
    await page.route('**/api/library/accounts/a1/works/w1/delete-media', r => {
      singleDeletes.push('w1');
      hasMedia = false;
      return r.fulfill({ json: { ok: true, deleted_files: 1, freed_bytes: 12582912 } });
    });
    await page.route('**/api/library/accounts/a1/delete-media', r => {
      batchDeletes.push(r.request().postDataJSON());
      hasMedia = false;
      return r.fulfill({ json: { ok: true, deleted_files: 1, freed_bytes: 12582912 } });
    });
    await page.route('**/api/library/media-stats', r => r.fulfill({
      json: {
        ok: true,
        total_count: 5,
        total_bytes: 52428800,
        transcript_cache_path: 'webapp/transcript-cache',
        scopes: [
          { key: 'workspace', label: '对标工作台留存与临时音视频', path: 'webapp/downloaded-media', count: 2, bytes: 10485760, default_checked: true, note: '仅删音视频原文件，保留逐字稿' },
          { key: 'wx_channels', label: '微信视频号助手下载视频', path: 'tools/wx_channel-v5.7.9/app/downloads', count: 3, bytes: 41943040, default_checked: true, note: '保留 records 元数据' },
        ],
      },
    }));
    await page.route('**/api/library/media-cleanup', r => {
      cleanups.push(r.request().postDataJSON());
      return r.fulfill({ json: { ok: true, deleted_files: 5, freed_bytes: 52428800 } });
    });
    await page.route('**/api/library/accounts/a1/works/w1/content', r => r.fulfill({
      json: {
        title: '带音视频的作品',
        account: '媒体清理测试号',
        platform: 'channels',
        transcript: '测试口播文字内容',
        content: '# 带音视频的作品\n\n## 口播逐字稿\n\n测试口播文字内容',
        is_video: true,
        has_media: hasMedia,
        media_path: hasMedia ? 'C:/demo/video.mp4' : '',
        media_size: hasMedia ? 12582912 : 0,
        commerce: { status: 'no_signal', suspected: false, reason: '无推广' },
      },
    }));
    await page.route(/\/api\/library\/(?:accounts\/a1\/)?works\?/, r => r.fulfill({
      json: {
        account: accounts[0],
        total: 1,
        page: 1,
        items: [{
          id: 'w1',
          account_id: 'a1',
          title: '带音视频的作品',
          is_video: true,
          has_transcript: true,
          has_analysis: true,
          has_media: hasMedia,
          media_size: hasMedia ? 12582912 : 0,
          commerce: { status: 'no_signal', suspected: false, reason: '无推广' },
        }],
      },
    }));

    await page.goto(process.argv[2] || process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:7801');
    await page.locator('[data-split-account="a1"]').click();
    await page.locator('[data-reveal-work="w1"]').waitFor();

    // 1. Row button jumps to local file
    await page.locator('[data-reveal-work="w1"]').click();
    await page.waitForFunction(() => document.querySelector('#toast')?.textContent.includes('已在文件管理器定位'));
    assert.deepEqual(reveals, ['w1']);

    // 2. Batch selection dock deletes checked media
    await page.locator('[data-work="w1"]').check();
    await page.locator('#deleteSelectedMedia').click();
    await page.locator('.confirm-dialog button[value="accept"]').click();
    await page.waitForFunction(() => document.querySelector('#toast')?.textContent.includes('已清除 1 个音视频文件'));
    assert.deepEqual(batchDeletes[0].ids, ['w1']);

    // 3. Reader drawer shows reveal & single delete when hasMedia=true
    hasMedia = true;
    await page.locator('[data-read-work="w1"]').click();
    await page.locator('[data-reveal-media]').waitFor();
    await page.locator('[data-reveal-media]').click();
    assert.equal(reveals.length, 2);
    await page.locator('[data-delete-media]').click();
    await page.locator('.confirm-dialog button[value="accept"]').click();
    await page.waitForFunction(() => document.querySelector('#toast')?.textContent.includes('已删除音视频'));
    assert.deepEqual(singleDeletes, ['w1']);
    await page.locator('#archiveDialog .archive-close').click();

    // 4. Global 1-click cleanup dialog
    await page.locator('[data-open-media-cleanup]').click();
    await page.locator('[data-cleanup-run]').waitFor();
    await page.locator('[data-cleanup-run]').click();
    await page.waitForFunction(() => document.querySelector('#toast')?.textContent.includes('清理完成：删除 5 个文件'));
    assert.deepEqual(cleanups[0].scopes, ['workspace', 'wx_channels']);

    assert.deepEqual(errors, []);
    console.log('PASS: reveal media button, single delete, batch selection media delete, and global 1-click cleanup');
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exit(1); });
