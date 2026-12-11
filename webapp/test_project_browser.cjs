const assert=require('node:assert/strict');
const {chromium}=require('playwright');
(async()=>{
 const browser=await chromium.launch({headless:true,channel:'chrome'});
 try{
  const page=await browser.newPage({viewport:{width:1600,height:1000}}),errors=[];page.on('pageerror',e=>errors.push(e.message));
  const account={id:'a',name:'项目内容测试',platform:'channels',category:'历史',count:1};
  let transcript='',analysis='已保存的发布文案分析',updated='',processing=null,exports=0,submissions=[],builds=0;
  await page.route('**/api/library/accounts',r=>r.fulfill({json:{items:[account]}}));
  await page.route('**/api/library/jobs',r=>r.fulfill({json:{items:[]}}));
  await page.route('**/api/library/capabilities',r=>r.fulfill({json:{analysis_modes:['smart','text','video','transcript'],task_queue:true,project_storage:true,smart_mode:true,process_pending:true}}));
  await page.route('**/api/library/accounts/a/seen',r=>r.fulfill({json:{ok:true}}));
  await page.route('**/api/library/accounts/a/works/1/content',r=>r.fulfill({json:{title:'测试发布文案',account:account.name,platform:'channels',content:'# 测试发布文案\n\n## 原始发布文案\n\n只在项目中阅读 <script>禁止执行</script>\n'+(transcript?'\n## 口播逐字稿\n\n来源：本地测试\n\n'+transcript:'')+(analysis?'\n## 分析\n\n'+analysis:''),transcript,analysis,updated,processing,is_video:true,error:'',path:exports?'C:/test/vault/saved.md':''}}));
  await page.route('**/api/library/accounts/a/analyze',r=>{
   const body=r.request().postDataJSON();submissions.push(body);processing={status:'queued',stage:'排队中'};
   setTimeout(()=>{
    if(!transcript)transcript='只有口播中出现的检索词';
    analysis='依据真实口播的分析';
    updated=String(Date.now());processing=null;
   },350);
   return r.fulfill({json:{ok:true,id:'job'}});
  });
  await page.route('**/api/library/accounts/a/export',r=>{exports++;return r.fulfill({json:{ok:true,count:1,paths:['C:/test/vault/saved.md']}});});
  await page.route('**/api/library/accounts/a/process-pending',r=>{builds++;return r.fulfill({json:{ok:true,count:transcript?0:1}});});
  await page.route('**/api/library/accounts/a/build-transcripts',r=>{builds++;return r.fulfill({json:{ok:true,count:transcript?0:1}});});
  await page.route(/\/api\/library\/(?:accounts\/a\/)?works\?/,r=>{
   const u=new URL(r.request().url()),query=u.searchParams.get('q')||'',matches=!query||('测试发布文案'+transcript+analysis).includes(query);
   if(u.searchParams.get('group'))return r.fulfill({json:{total:matches?1:0,groups:matches?[{...account,total:1}]:[]}});
   return r.fulfill({json:{account,total:matches?1:0,items:matches?[{id:'1',account_id:'a',title:'测试发布文案',is_video:true,has_transcript:!!transcript,has_analysis:!!analysis,note:exports?'C:/test/vault/saved.md':''}]:[]}});
  });
  await page.goto(process.env.WORKSPACE_TEST_URL||'http://127.0.0.1:7800');await page.locator('[data-split-account="a"]').click();await page.locator('tbody tr').first().waitFor();
  await page.locator('[data-read-work="1"]').click();await page.locator('[data-smart-process]').waitFor();
  assert.equal(submissions.length,0,'Reading must not initiate acquisition');assert.equal(exports,0);
  assert.match(await page.locator('#archiveContent').innerText(),/只在项目中阅读/);assert.equal(await page.locator('#archiveContent script').count(),0);
  await page.locator('[data-smart-process]').click();await page.waitForFunction(()=>document.querySelector('#archiveContent').textContent.includes('只有口播中出现'));
  assert.equal(submissions[0].destination,'project');assert.equal(submissions[0].mode,'smart');assert.equal(exports,0);
  await page.locator('[data-export-content]').click();await page.waitForFunction(()=>!document.querySelector('#archiveObsidian').classList.contains('hidden'));assert.equal(exports,1);
  await page.locator('#archiveDialog .archive-close').click();
  await page.locator('#scopeQuery').fill('只有口播');await page.waitForFunction(()=>document.querySelector('.works-summary').textContent==='1 条匹配作品');
  await page.locator('[data-work="1"]').check();await page.locator('#exportSelected').click();await page.waitForTimeout(150);assert.equal(exports,2);assert.equal(submissions.length,1,'Export does not rerun extraction or analysis');
  await page.locator('[data-process-pending]').click();await page.waitForFunction(()=>document.querySelector('#toast').textContent.includes('没有待处理'));assert.equal(builds,1);
  await page.locator('[data-work="1"]').check();await page.locator('#analyzeButton').click();await page.waitForTimeout(200);assert.equal(submissions.at(-1).destination,'project');assert.equal(submissions.at(-1).mode,'smart');
  assert.deepEqual(errors,[]);console.log('PASS: read without downloading; queued acquisition updates reader; local analysis; fulltext search; separate reader/selection exports; missing-only batch; project destination; escaped content');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
