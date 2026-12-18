const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const html = fs.readFileSync(path.join(__dirname, 'workspace.html'), 'utf8');
const script = html.split('<script>')[1].split('</script>')[0];
new vm.Script(script); // Also check the complete inline script for syntax errors.
const integration = fs.readFileSync(path.join(__dirname, 'integration.js'), 'utf8');
new vm.Script(integration);
const source = script.slice(script.indexOf('async function analyze()'), script.indexOf('async function showJobs()'));

function harness({status=200, modes=['text','video','transcript'], ids=['1'], error}={}) {
  const button = {disabled:false};
  const calls = [], messages = [];
  let shown = 0;
  const context = vm.createContext({
    current:'account-1', selected:new Set(ids),
    $:id=>id==='analyzeButton'?button:{value:'transcript'},
    fetch:async()=>({status, ok:status===200, json:async()=>({analysis_modes:modes,task_queue:true,project_storage:true})}),
    api:async(...args)=>{calls.push(args);if(error)throw Error(error);return {ok:true}},
    toast:message=>messages.push(message), showJobs:async()=>shown++,
    renderSelection:()=>{}, refreshJobStatus:()=>{}, document:{querySelectorAll:()=>[]},
  });
  vm.runInContext(source, context);
  return {context, button, calls, messages, shown:()=>shown, run:()=>context.analyze()};
}

test('transcript submission preserves IDs and mode, stays on works for new selections', async()=>{
  const h=harness();await h.run();
  assert.equal(h.calls.length,1);
  assert.equal(h.calls[0][0],'library/accounts/account-1/analyze');
  assert.equal(h.calls[0][1],'POST');
  assert.equal(JSON.stringify(h.calls[0][2]),JSON.stringify({ids:['1'],mode:'transcript',destination:'project'}));
  assert.equal(h.context.selected.size,0);
  assert.equal(h.shown(),0);
  assert.match(h.messages[0],/可以继续选择作品/);
  assert.equal(h.button.disabled,false);
});

for (const status of [404,405]) test(`old backend (${status}) asks to restart and retains selection`,async()=>{
  const h=harness({status});await h.run();
  assert.equal(h.calls.length,0);
  assert.match(h.messages[0],/启动视频拆解控制台.bat/);
  assert.equal(h.context.selected.size,1);
  assert.equal(h.button.disabled,false);
});

test('incompatible backend never submits an unsupported mode',async()=>{
  const h=harness({modes:['text','video']});await h.run();
  assert.equal(h.calls.length,0);
  assert.match(h.messages[0],/重启控制台/);
});

test('failed submission keeps selection and enables retry',async()=>{
  const h=harness({error:'请先在微信打开视频号'});await h.run();
  assert.equal(h.context.selected.size,1);
  assert.equal(h.messages[0],'请先在微信打开视频号');
  assert.equal(h.button.disabled,false);
  assert.equal(h.shown(),0);
});

test('empty and excessive selections are rejected before POST',async()=>{
  for(const ids of [[],Array.from({length:201},(_,i)=>String(i))]) {
    const h=harness({ids});await h.run();
    assert.equal(h.calls.length,0);
    assert.match(h.messages[0],ids.length?/200/:/至少 1 条/);
  }
});

test('double clicks submit only once',async()=>{
  const h=harness();await Promise.all([h.run(),h.run()]);
  assert.equal(h.calls.length,1);
});

test('navigation during capability check retains the new account selection',async()=>{
  const h=harness();
  h.context.fetch=async()=>{
    h.context.current='account-2';h.context.selected=new Set(['other']);
    return {status:200,ok:true,json:async()=>({analysis_modes:['transcript'],task_queue:true,project_storage:true})};
  };
  await h.run();
  assert.equal(h.calls[0][0],'library/accounts/account-1/analyze');
  assert.deepEqual([...h.context.selected],['other']);
  assert.equal(h.shown(),0);
});

test('new choices made while submitting are preserved',async()=>{
  const h=harness();
  h.context.api=async()=>{h.context.selected.add('new');return {ok:true}};
  await h.run();assert.deepEqual([...h.context.selected],['new']);
});

test('backend without queue support requires restart',async()=>{
  const h=harness();
  h.context.fetch=async()=>({status:200,ok:true,json:async()=>({analysis_modes:['transcript'],project_storage:true})});
  await h.run();assert.equal(h.calls.length,0);assert.match(h.messages[0],/队列尚未加载/);
});

test('job cards show real progress, unknown progress, queue position, and escape source text',()=>{
  const context=vm.createContext({Date,esc:s=>String(s??'').replaceAll('<','&lt;').replaceAll('"','&quot;')});
  vm.runInContext(script.slice(script.indexOf('function elapsed('),script.indexOf('async function renderJobs()')),context);
  const job={account:'<script>',status:'running',done:0,total:1,notes:[],errors:[],stage:'下载',stage_percent:42,started_at:Date.now()/1000-20};
  let card=context.jobCard(job);
  assert.match(card,/value="42"/);assert.match(card,/42%/);assert.match(card,/耗时 20 秒/);
  assert.doesNotMatch(card,/<script>/);
  card=context.jobCard({...job,stage_percent:null});
  assert.match(card,/<progress class="stage-progress" max="100"\s+aria-label/);
  assert.doesNotMatch(card,/0%/);
  card=context.jobCard({...job,status:'queued',queue_position:2,created_at:Date.now()/1000});
  assert.match(card,/排队第 2 批/);assert.doesNotMatch(card,/stage-panel/);
});

// Some WKWebView hosts reject :popover-open even on recent macOS versions.
for (const support of ['missing', 'methods only', 'native']) {
  test('workspace navigation and action menus with Popover support: ' + support, () => {
    const native = support === 'native';
    class HTMLElement {}
    if (support !== 'missing') Object.assign(HTMLElement.prototype, {
      popover: null,
      showPopover() { assert.ok(native); this.open = true; },
      hidePopover() { assert.ok(native); this.open = false; },
    });

    const rect = () => ({width: 170, height: 90, right: 300, top: 20, bottom: 50});
    const button = {setAttribute() {}, focus() {}};
    const menu = Object.assign(new HTMLElement(), {
      style: {}, getBoundingClientRect: rect, matches: () => !!menu.open,
      contains: el => el === button, querySelector: () => button, replaceChildren() {}, append() {},
    });
    const document = new EventTarget();
    document.createElement = () => button;
    document.querySelectorAll = selector => {
      if (selector.includes(':popover-open')) {
        if (!native) throw new SyntaxError('Invalid selector: ' + selector);
        return menu.open ? [menu] : [];
      }
      return [];
    };
    document.querySelector = selector => document.querySelectorAll(selector)[0] || null;
    const context = vm.createContext({
      document, HTMLElement, window: new EventTarget(), MutationObserver: class { observe() {} },
      $: () => ({classList: {toggle() {}, add() {}}}), stopPoll() {}, view: null,
      railContextMenu: menu, innerWidth: 800, innerHeight: 600,
    });
    vm.runInContext(fs.readFileSync(path.join(__dirname, 'design.js'), 'utf8'), context);
    context.UI = context.window.UI;
    vm.runInContext(script.slice(script.indexOf('function nav('), script.indexOf('async function loadAccounts(')), context);
    vm.runInContext(integration.slice(integration.indexOf('function showContextPopover('), integration.indexOf('function getVisibleRailIds(')), context);
    context.nav('accounts');
    assert.equal(context.view, 'accounts');

    const anchor = {getBoundingClientRect: rect, setAttribute() {}, focus() { this.focused = true; }};
    let calls = 0;
    const open = () => context.showContextPopover(anchor, [{label: 'test', onClick: () => calls++}]);
    const visible = () => native ? menu.open : !menu.hidden;
    open();
    assert.equal(visible(), true);
    context.nav('jobs');
    assert.equal(context.view, 'jobs');
    assert.equal(visible(), false);

    if (!native) {
      open();
      document.dispatchEvent(Object.assign(new Event('keydown'), {key: 'Escape'}));
      assert.equal(visible(), false);
      assert.equal(anchor.focused, true);
      open();
      document.dispatchEvent(new Event('pointerdown'));
      assert.equal(visible(), false);
    }
    assert.equal(calls, 0);
    open();
    button.onclick();
    assert.equal(calls, 1);
    assert.equal(visible(), false);
  });
}
