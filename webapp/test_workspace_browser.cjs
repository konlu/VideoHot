const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const {performance} = require('node:perf_hooks');

(async()=>{
  const browser=await chromium.launch({headless:true,channel:'chrome'});
  try{
    const page=await browser.newPage({viewport:{width:1500,height:950}});
    const errors=[],requests=[];page.on('pageerror',e=>errors.push(e.message));
    const accounts=[{id:'a',name:'甲账号',platform:'channels',category:'历史',count:85},{id:'b',name:'乙账号',platform:'douyin',category:'知识',count:3}];
    const works=Array.from({length:88},(_,i)=>({id:String(i),account_id:i<85?'a':'b',account_name:i<85?'甲账号':'乙账号',title:`作品 ${i} ${i%2?'历史':'科学'}`,published:1000+i,likes:i,collects:88-i,shares:i,comments:i}));
    await page.route('**/api/library/accounts',r=>r.fulfill({json:{items:accounts}}));
    await page.route('**/api/library/**/seen',r=>r.fulfill({json:{ok:true}}));
    await page.route(/\/api\/library\/(?:accounts\/[^/]+\/)?works\?/,async route=>{
      const u=new URL(route.request().url()),q=u.searchParams.get('q')||'',sort=u.searchParams.get('sort'),aid=u.pathname.match(/accounts\/([^/]+)\/works/)?.[1];
      requests.push({q,sort,aid});
      let items=works.filter(w=>(!aid||w.account_id===aid)&&(!q||w.title.includes(q)));
      if(u.searchParams.get('platform'))items=items.filter(w=>accounts.find(a=>a.id===w.account_id).platform===u.searchParams.get('platform'));
      if(u.searchParams.get('category'))items=items.filter(w=>accounts.find(a=>a.id===w.account_id).category===u.searchParams.get('category'));
      if(sort==='archived'||u.searchParams.get('archived'))items=[];
      if(sort&&sort!=='platform'&&sort!=='archived')items.sort((a,b)=>b[sort]-a[sort]);
      if(u.searchParams.get('group')==='account'){
        const groups=accounts.map(a=>({...a,total:items.filter(w=>w.account_id===a.id).length})).filter(a=>a.total);
        if(q==='历史')await new Promise(resolve=>setTimeout(resolve,450));
        await route.fulfill({json:{total:items.length,groups}}).catch(()=>{});return;
      }
      const total=items.length,p=Number(u.searchParams.get('page')||1);items=items.slice((p-1)*40,p*40);
      if(q==='历史')await new Promise(resolve=>setTimeout(resolve,450));
      await route.fulfill({json:{account:accounts.find(a=>a.id===aid)||null,total,items,page:p}}).catch(()=>{});
    });
    await page.goto(process.env.WORKSPACE_TEST_URL||'http://127.0.0.1:7801/');
    await page.locator('.scope-placeholder').waitFor();
    assert.equal(requests.length,0,'Entering accounts must not load works before a selection');
    assert.equal(await page.locator('.split-account-item.active').count(),0);
    await page.locator('[data-account-filter="douyin"]').click();
    assert.equal(requests.length,0,'Filtering the account list must not open works');
    await page.locator('[data-account-filter="all"]').click();
    await page.locator('[data-split-account="b"]').click();
    await page.waitForFunction(()=>document.querySelector('.works-summary').textContent==='3 条作品');
    assert.equal(await page.locator('.split-detail-head h1').innerText(),'乙账号');
    await page.locator('#navAccounts').click();await page.locator('.scope-placeholder').waitFor();
    assert.equal(await page.locator('tbody tr').count(),0);
    await page.locator('[data-all-works]').click();
    await page.locator('#scopeResults tbody tr').first().waitFor();
    assert.equal(await page.locator('tbody tr').count(),40);
    await page.locator('#next').click();await page.waitForFunction(()=>document.querySelector('.pager span').textContent==='2 / 3');
    await page.getByRole('combobox',{name:'作品排序'}).click();await page.getByRole('option',{name:'收藏高到低',exact:true}).click();
    await page.waitForFunction(()=>document.querySelector('.pager span').textContent==='1 / 3');assert.equal(requests.at(-1).sort,'collects');
    const input=page.locator('#scopeQuery');await input.fill('历史');await page.waitForTimeout(330);
    const before=performance.now();await page.getByRole('button',{name:'清除筛选',exact:true}).click();
    await page.waitForFunction(()=>document.querySelector('.works-summary').textContent==='88 条作品');
    console.log('clear filter ms:',Math.round(performance.now()-before));
    await page.waitForTimeout(600);assert.equal(await input.inputValue(),'');assert.equal(await page.locator('tbody tr').count(),40);
    await page.locator('[data-split-account="a"]').click();await page.waitForFunction(()=>document.querySelector('.works-summary').textContent==='85 条作品');
    await input.fill('科学');await page.waitForFunction(()=>document.querySelector('.works-summary').textContent==='43 条匹配作品');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'scopeQuery');
    await input.fill('历史');await page.waitForTimeout(330);
    await page.locator('[data-split-account="b"]').click();await page.waitForFunction(()=>document.querySelector('.works-summary').textContent==='3 条作品');assert.equal(await input.inputValue(),'');
    await page.locator('[data-all-works]').click();await page.waitForFunction(()=>document.querySelector('.works-summary').textContent==='88 条作品');
    await page.locator('[data-account-filter="douyin"]').click();await page.waitForFunction(()=>document.querySelector('.works-summary').textContent==='3 条作品');
    await page.locator('[data-account-filter="all"]').click();await page.waitForFunction(()=>document.querySelector('.works-summary').textContent==='88 条作品');
    await page.locator('[data-account-filter="archived"]').click();await page.waitForFunction(()=>document.querySelector('.works-summary').textContent==='0 条作品');
    await page.getByRole('button',{name:'清除筛选',exact:true}).click();await page.waitForFunction(()=>document.querySelector('.works-summary').textContent==='88 条作品');
    assert.equal(await page.locator('.split-accounts-head #scopeCategory').count(),1);
    assert.equal(await page.locator('.split-controls #scopeCategory').count(),0);
    await input.fill('作品');await page.waitForFunction(()=>document.querySelectorAll('[data-result-account]').length===2);
    const firstGroup=page.locator('[data-result-account="a"]');
    assert.match(await firstGroup.locator('summary').innerText(),/甲账号.*历史.*85 条匹配/s);
    await firstGroup.locator('tbody tr').first().waitFor();assert.equal(await firstGroup.locator('tbody tr').count(),40);
    await firstGroup.locator('[data-group-next]').click();await page.waitForFunction(()=>document.querySelector('[data-result-account="a"] .pager span').textContent==='2 / 3');
    await page.locator('[data-result-account="b"] summary').click();
    await page.locator('[data-result-account="b"] tbody tr').first().waitFor();
    assert.equal(await page.locator('[data-result-account="b"] tbody tr').count(),3);
    assert.match(await page.locator('[data-result-account="b"] summary').innerText(),/乙账号.*知识.*3 条匹配/s);
    await page.locator('[data-result-account="b"] [data-view-matches]').click();
    await page.waitForFunction(()=>document.querySelector('.works-summary').textContent==='3 条匹配作品');assert.equal(await input.inputValue(),'作品');
    await page.locator('[data-all-works]').click();await page.locator('[data-result-account]').first().waitFor();
    await page.getByRole('combobox',{name:'账号分类',exact:true}).click();await page.getByRole('option',{name:'历史',exact:true}).click();
    await page.waitForFunction(()=>document.querySelectorAll('[data-result-account]').length===1);
    assert.match(await page.locator('[data-result-account] summary').innerText(),/甲账号/);
    await page.getByRole('button',{name:'清除筛选',exact:true}).click();await page.waitForFunction(()=>document.querySelector('.works-summary').textContent==='88 条作品');
    for(const name of ['navigation','accounts']){
      const selector=name==='navigation'?'body > aside':'.split-accounts';
      const width=await page.locator(selector).evaluate(el=>el.getBoundingClientRect().width);
      const handle=page.locator(`[data-rail-resize="${name}"]`),r=await handle.boundingBox();
      await page.mouse.move(r.x+r.width/2,r.y+50);await page.mouse.down();await page.mouse.move(r.x+r.width/2+50,r.y+50,{steps:8});await page.mouse.up();
      const after=await page.locator(selector).evaluate(el=>el.getBoundingClientRect().width);assert.ok(after>=width+45,`${name} resized ${width} -> ${after}`);
      const button=page.locator(`[data-rail-toggle="${name}"]`);
      await button.evaluate(el=>el.blur());await page.mouse.move(1200,20);await page.waitForTimeout(150);
      assert.equal(await button.evaluate(el=>getComputedStyle(el).opacity),'0');
      await handle.hover({position:{x:4,y:40}});await page.waitForTimeout(150);
      assert.equal(await button.evaluate(el=>getComputedStyle(el).opacity),'1');
      await button.click();assert.equal(await button.getAttribute('aria-expanded'),'false');assert.ok(await button.isVisible());
      await button.evaluate(el=>el.blur());await page.mouse.move(1200,20);await page.waitForTimeout(150);assert.equal(await button.evaluate(el=>getComputedStyle(el).opacity),'1','Closed rail must keep its reopen button visible');await button.click();assert.equal(await page.locator(selector).evaluate(el=>el.getBoundingClientRect().width),after);
    }
    const saved=await page.evaluate(()=>localStorage.getItem('research-rails'));await page.reload();await page.locator('.scope-placeholder').waitFor();assert.equal(await page.locator('tbody tr').count(),0);assert.equal(await page.evaluate(()=>localStorage.getItem('research-rails')),saved);
    // The shared UI observer must settle; an endless mutation loop made filtering appear frozen.
    const mutations=await page.evaluate(async()=>{let n=0;const observer=new MutationObserver(records=>n+=records.length);observer.observe(document.body,{subtree:true,childList:true,attributes:true});await new Promise(r=>setTimeout(r,350));observer.disconnect();return n;});
    assert.ok(mutations<30,`idle mutation count ${mutations}`);
    if(process.env.WORKSPACE_TEST_SCREENSHOT)await page.screenshot({path:process.env.WORKSPACE_TEST_SCREENSHOT,fullPage:true});
    assert.deepEqual(errors,[]);console.log('PASS: scopes, sorting, pagination, stale search/clear, input focus, platform, drag, collapse/reopen, persistence, idle mutations:',mutations);
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
