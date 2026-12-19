const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const html = fs.readFileSync(path.join(__dirname, 'workspace.html'), 'utf8');
const script = html.split('<script>')[1].split('</script>')[0];
new vm.Script(script); // Also check the complete inline script for syntax errors.
new vm.Script(fs.readFileSync(path.join(__dirname, 'design.js'), 'utf8'));
new vm.Script(fs.readFileSync(path.join(__dirname, 'integration.js'), 'utf8'));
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

test('nav and UI popover fallback work when :popover-open selector is unsupported',()=>{
  const navSource=script.slice(script.indexOf('function nav('),script.indexOf('async function loadAccounts('));
  const openMenuEl={
    hidden:false,
    classes:new Set(['select-menu','is-open']),
    classList:{remove:c=>openMenuEl.classes.delete(c),add:c=>openMenuEl.classes.add(c),contains:c=>openMenuEl.classes.has(c)},
  };
  const cls=()=>({toggle:()=>{},add:()=>{},remove:()=>{}});
  const navCtx=vm.createContext({
    view:'',stopPoll:()=>{},
    $:()=>({classList:cls()}),
    window:{},
    document:{
      querySelectorAll(sel){
        if(sel.includes(':popover-open'))throw new SyntaxError("'.select-menu:popover-open' is not a valid selector.");
        if(sel==='.select-menu.is-open')return [openMenuEl];
        return [];
      },
    },
  });
  vm.runInContext(navSource,navCtx);
  navCtx.nav('accounts');
  assert.equal(navCtx.view,'accounts');
  assert.equal(openMenuEl.classes.has('is-open'),false);
  assert.equal(openMenuEl.hidden,true);

  const designCode=fs.readFileSync(path.join(__dirname,'design.js'),'utf8');
  function makeEl(tag='div'){
    const classes=new Set(), attrs=new Map(), children=[], listeners=new Map();
    const el={
      tagName:tag.toUpperCase(),className:'',id:'',hidden:false,disabled:false,style:{},children,isConnected:true,
      classList:{add:c=>classes.add(c),remove:c=>classes.delete(c),contains:c=>classes.has(c),toggle:(c,v)=>v===undefined?(classes.has(c)?classes.delete(c):classes.add(c)):(v?classes.add(c):classes.delete(c))},
      setAttribute:(k,v)=>attrs.set(k,String(v)),getAttribute:k=>attrs.get(k)??null,
      addEventListener:(t,fn)=>{if(!listeners.has(t))listeners.set(t,[]);listeners.get(t).push(fn)},
      append:(...nodes)=>children.push(...nodes),before:()=>{},remove:()=>{},replaceChildren:()=>{children.length=0},
      insertAdjacentHTML:()=>{},querySelector:()=>null,querySelectorAll:()=>[],
      matches:sel=>{if(sel.includes(':popover-open'))throw new SyntaxError(`'${sel}' is not a valid selector.`);return false},
      getBoundingClientRect:()=>({left:10,top:20,right:110,bottom:50,width:100,height:30}),
      contains:node=>node===el||children.includes(node),
      focus:()=>{},
    };
    return el;
  }
  const win={addEventListener:()=>{},innerWidth:1280,innerHeight:800};
  const doc={
    body:makeEl('body'),
    createElement:tag=>makeEl(tag),
    addEventListener:()=>{},
    querySelectorAll:sel=>{
      if(sel.includes(':popover-open'))throw new SyntaxError(`'${sel}' is not a valid selector.`);
      return [];
    },
  };
  const designCtx=vm.createContext({
    window:win,document:doc,HTMLElement:function(){},MutationObserver:function(){return {observe:()=>{}}},
    requestAnimationFrame:()=>{},innerWidth:1280,innerHeight:800,
  });
  designCtx.HTMLElement.prototype={showPopover(){throw Error('should not call showPopover')},hidePopover(){throw Error('should not call hidePopover')}};
  vm.runInContext(designCode,designCtx);
  assert.equal(win.UI.supportsPopover,false);

  const menu=makeEl('div');
  menu.hidden=true;
  let closed=0;
  win.UI.openMenuEl(menu,()=>{closed++},makeEl('button'));
  assert.equal(win.UI.isMenuOpen(menu),true);
  assert.equal(menu.hidden,false);
  win.UI.closeMenuEl(menu);
  assert.equal(win.UI.isMenuOpen(menu),false);
  assert.equal(menu.hidden,true);
  assert.equal(closed,1);
});
