const assert=require('node:assert/strict');
const {chromium}=require('playwright');
(async()=>{
 const browser=await chromium.launch({headless:true,channel:'chrome'});
 try{
  const page=await browser.newPage({viewport:{width:1500,height:950}}),errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  let accounts=[{id:'a',name:'刷新测试账号',platform:'channels',category:'历史',count:45,new_count:2,syncing:false,error:''},{id:'b',name:'另一账号',platform:'douyin',category:'知识',count:3,new_count:0,syncing:false,error:''}];
  let worksCalls=0,posts=0,failPost=false;
  await page.route('**/api/library/accounts',r=>r.fulfill({json:{items:accounts}}));
  await page.route('**/api/library/accounts/*/seen',r=>r.fulfill({json:{ok:true}}));
  await page.route('**/api/library/accounts/*/refresh',r=>{
   posts++;if(failPost)return r.fulfill({status:500,json:{error:'提交失败测试'}});
   const id=r.request().url().match(/accounts\/([^/]+)\/refresh/)[1];accounts=accounts.map(a=>a.id===id?{...a,syncing:true,error:''}:a);return r.fulfill({json:{ok:true}});
  });
  await page.route('**/api/library/refresh-all',r=>{posts++;accounts=accounts.map(a=>({...a,syncing:true,error:''}));return r.fulfill({json:{ok:true,count:2}});});
  await page.route(/\/api\/library\/(?:accounts\/[^/]+\/)?works\?/,r=>{
   worksCalls++;const u=new URL(r.request().url()),id=u.pathname.match(/accounts\/([^/]+)\/works/)?.[1],a=accounts.find(a=>a.id===id),n=Number(u.searchParams.get('page')||1);
   const items=Array.from({length:a?.count||48},(_,i)=>({id:String(i),title:`测试作品 ${i}`,index:i+1,likes:i,new:i<2,account_id:id||'a',is_ad:true,ad_label:'不得信任的旧标签'})).slice((n-1)*40,n*40);
   return r.fulfill({json:{account:a,total:a?.count||48,items}});
  });
  await page.goto(process.env.WORKSPACE_TEST_URL||'http://127.0.0.1:7800');await page.locator('.scope-placeholder').waitFor();
  const badge=page.locator('[data-split-account="a"] .account-new-badge');assert.equal(await badge.innerText(),'新增 2');assert.equal(await badge.evaluate(e=>getComputedStyle(e).color),'rgb(255, 198, 109)');
  await page.locator('[data-split-account="a"]').click();await page.locator('tbody tr').first().waitFor();
  assert.equal(await page.locator('.badge-commerce').count(),0);
  await page.locator('[data-work="0"]').check();
  await page.locator('.split-detail').evaluate(e=>e.scrollTop=180);
  await page.locator('[data-refresh-account]').click();
  const button=page.locator('[data-refresh-account]');assert.equal(await button.isDisabled(),true);
  await page.waitForFunction(()=>document.querySelector('.refresh-feedback').textContent.includes('已获取'));
  const calls=worksCalls;
  await page.evaluate(()=>{window.originalRow=document.querySelector('tbody tr');window.originalTable=document.querySelector('table');});
  assert.equal(await button.locator('.icon').evaluate(e=>getComputedStyle(e).animationName),'refresh-turn');
  const transform=await button.locator('.icon').evaluate(e=>getComputedStyle(e).transform);await page.waitForTimeout(200);
  assert.notEqual(await button.locator('.icon').evaluate(e=>getComputedStyle(e).transform),transform);
  await page.waitForTimeout(3100);
  assert.equal(worksCalls,calls,'status polling must not refetch or rebuild works');
  assert.equal(await page.evaluate(()=>window.originalRow===document.querySelector('tbody tr')),true);
  accounts=accounts.map(a=>a.id==='a'?{...a,syncing:false,refreshed:'2026-09-09',count:45}:a);
  await page.waitForFunction(()=>document.querySelector('.refresh-feedback').textContent.includes('刷新完成'));
  assert.equal(await button.isDisabled(),false);
  assert.equal(await page.evaluate(()=>window.originalTable===document.querySelector('table')),true,'unchanged completion must keep the table mounted');
  assert.equal(await page.locator('[data-work="0"]').isChecked(),true);
  await button.click();await page.waitForFunction(()=>document.querySelector('.refresh-feedback').textContent.includes('已获取'));
  accounts=accounts.map(a=>a.id==='a'?{...a,syncing:false,error:'平台连接中断'}:a);
  await page.waitForFunction(()=>document.querySelector('.refresh-feedback').textContent.includes('刷新失败'));
  assert.match(await page.locator('.refresh-feedback').innerText(),/平台连接中断/);assert.equal(await button.isDisabled(),false);
  failPost=true;await button.click();await page.waitForFunction(()=>document.querySelector('.refresh-feedback').textContent.includes('刷新请求失败'));assert.equal(await button.isDisabled(),false);failPost=false;
  await page.locator('[data-refresh-all]').click();await page.waitForFunction(()=>document.querySelector('[data-refresh-all]').textContent.includes('2 个账号'));
  await page.locator('[data-split-account="b"]').click();await page.locator('tbody tr').first().waitFor();assert.equal(await page.locator('[data-refresh-account]').isDisabled(),true);
  accounts=accounts.map(a=>({...a,syncing:false,count:a.count+1,error:''}));
  await page.waitForFunction(()=>document.querySelector('.refresh-feedback').textContent.includes('刷新完成'));
  assert.match(await page.locator('.refresh-feedback').innerText(),/新增 1 条/);assert.equal(await page.locator('[data-refresh-all]').isDisabled(),false);
  assert.deepEqual(errors,[]);console.log('PASS: orange new badge; persistent spinner; unchanged table/selection; success, failure, submit failure; refresh all across navigation; no unsupported commerce labels. POSTs:',posts);
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
