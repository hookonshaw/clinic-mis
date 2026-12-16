// Run with Node.js. Exercises the shipped script with an isolated DOM and HTTP adapter.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const nodes = new Map();
function node(selector) {
  if (!nodes.has(selector)) nodes.set(selector, {hidden:false,innerHTML:'',textContent:'',open:false,
    addEventListener(){},replaceChildren(){this.innerHTML='';},close(){this.open=false;},showModal(){this.open=true;},
    querySelector(s){return node(s);},querySelectorAll(){return [];}});
  return nodes.get(selector);
}
const context = {console,URLSearchParams,Intl,Date,JSON,Number,String,Object,Array,Set,Map,FormData,
  sessionStorage:{getItem(){return '';},setItem(){},removeItem(){}},
  document:{querySelector:node,querySelectorAll(){return [];},addEventListener(){}},
  setInterval(){},setTimeout(){},clearTimeout(){},confirm(){return true;},
  fetch:async()=>({ok:true,status:200,json:async()=>({})})};
context.globalThis=context;
vm.createContext(context);
let source=fs.readFileSync(path.join(__dirname,'../app/static/app.js'),'utf8');
source=source.replace(/\}\)\(\);\s*$/, 'globalThis.uiTest={esc,query,period,visitActions,api,state,patientsPage};})();');
vm.runInContext(source,context);
const ui=context.uiTest;
async function run(){
  assert.equal(ui.esc('<img src=x onerror="alert(1)">'), '&lt;img src=x onerror=&quot;alert(1)&quot;&gt;');
  const uri=ui.query('/invoices',{status:'',patient_id:303,limit:20,offset:0});
  assert.equal(uri,'/invoices?patient_id=303&limit=20&offset=0');
  assert.equal(ui.period('2026-12-31').to_at,'2027-01-01T00:00:00+03:00');
  const now=Date.now();
  ui.state.user={id:1,role:'doctor'};
  assert.match(ui.visitActions({id:1,status:'scheduled',starts_at:new Date(now+60000),ends_at:new Date(now+1260000)}),/disabled/);
  assert.doesNotMatch(ui.visitActions({id:1,status:'completed',starts_at:new Date(now),ends_at:new Date(now+1200000)}),/visit-start|visit-cancel|visit-move/);
  ui.state.user={id:1,role:'registrar'};
  assert.match(ui.visitActions({id:1,status:'scheduled',starts_at:new Date(now+60000),ends_at:new Date(now+1260000)}),/visit-move/);
  assert.doesNotMatch(ui.visitActions({id:1,status:'scheduled',starts_at:new Date(now+60000),ends_at:new Date(now+1260000)}),/visit-start/);
  ui.state.token='test-session';
  let request;
  context.fetch=async (url,options)=>{request={url,options};return {ok:true,status:200,json:async()=>({id:1})};};
  await ui.api('/invoices/1/pay',{method:'POST',data:{amount:1750,method:'card'}});
  assert.equal(request.options.headers.Authorization,'Bearer test-session');
  assert.deepEqual(JSON.parse(request.options.body),{amount:1750,method:'card'});
  const unsafeName='<img src=x onerror=alert(1)>';
  context.fetch=async()=>({ok:true,status:200,json:async()=>[{id:1,full_name:unsafeName,date_of_birth:'1990-01-01',phone:'123'}]});
  await ui.patientsPage();
  assert.ok(node('#page-content').innerHTML.includes('&lt;img'));
  assert.ok(!node('#page-content').innerHTML.includes(unsafeName));
  context.fetch=async()=>({ok:false,status:409,json:async()=>({detail:'Выбранное время уже занято'})});
  await assert.rejects(ui.api('/appointments'),/Выбранное время уже занято/);
  context.fetch=async()=>({ok:false,status:401,json:async()=>({detail:'Сессия истекла'})});
  await assert.rejects(ui.api('/auth/me'),/Сессия истекла/);
  assert.equal(ui.state.token,'');
  assert.equal(node('#workspace').hidden,true);
  assert.equal(node('#login-screen').hidden,false);
  console.log('Frontend smoke checks passed: safe rendering, request bodies, filters, roles, time boundaries and session expiry.');
}
run().catch(e=>{console.error(e);process.exitCode=1;});
