import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {test} from 'node:test';
const source = readFileSync(new URL('../../views/js/fan_control.js', import.meta.url), 'utf8');
const template = readFileSync(new URL('../../views/tools.html', import.meta.url), 'utf8');
const inline = [...template.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(match => match[1]);
const defaults = {enabled:true,rpm_feedback:true,min_pwm:64,start_pwm:100,interval:1,
  curve:[[40,80],[50,110],[60,170],[70,230],[75,255]]};
const settle = () => new Promise(resolve => setImmediate(resolve));
const response = (settings=defaults) => ({ok:true,json:async()=>({settings,defaults,
  service:'active',available:true,temperature:45,rpm:4000,pwm:95,error:null})});
function browser() {
  let epoch=0, elements, root;
  const requests=[], listeners=[], timers=[];
  const window={pfInitCacheDownload(){},confirm:()=>true};
  const context=vm.createContext({window,console,
    document:{getElementById:id=>id==='fan-control'?root:elements.get(id),querySelectorAll:()=>[],
      addEventListener:(name,listener)=>listeners.push(listener)},
    M:{FormSelect:{init(){}},Modal:{init(){}}},
    fetch:(url,options)=>new Promise((resolve,reject)=>requests.push({url,options,resolve,reject})),
    setTimeout:callback=>timers.push(callback),
  });
  function enter(first=false) {
    const generation=++epoch;
    window.pfPageAlive=()=>generation===epoch;
    elements=new Map();
    for(const name of ['enabled','rpm','min','start','interval','state','readings','fields','error','form','defaults','message','recalibrate',
      ...Array.from({length:5},(_,i)=>'temp-'+i),...Array.from({length:5},(_,i)=>'pwm-'+i)]) {
      elements.set('fan-'+name,{value:'',textContent:'',checked:false,disabled:true,handlers:{},
        addEventListener(name,fn){this.handlers[name]=fn;}});
    }
    root={dataset:{labels:JSON.stringify({active:'Running',saved:'Saved',error:'Connection error'})}};
    if(first) vm.runInContext(source,context);
    for(const script of inline) vm.runInContext(script,context);
    for(const listener of listeners.splice(0)) listener();
    return name=>elements.get('fan-'+name);
  }
  return {enter,requests,timers};
}
test('cached SPA visits bind once and ignore responses from the previous visit',async()=>{
  const b=browser(); b.enter(true); const el=b.enter();
  assert.equal(b.requests.length,2);
  b.requests[1].resolve(response()); await settle();
  b.requests[0].resolve(response({...defaults,interval:5})); await settle();
  assert.equal(el('interval').value,1);
  assert.equal(el('state').textContent,'Running');
});
test('polling preserves unsaved input and saving sends only validated settings fields',async()=>{
  const b=browser(); const el=b.enter(true);
  b.requests[0].resolve(response()); await settle();
  el('interval').value='2'; b.timers.shift()();
  b.requests[1].resolve(response()); await settle();
  assert.equal(el('interval').value,'2');
  const saved=el('form').handlers.submit({preventDefault(){}});
  const request=b.requests[2];
  assert.equal(request.options.headers['X-MFNavis-Request'],'fan-settings');
  assert.equal(JSON.parse(request.options.body).settings.interval,2);
  assert.equal(el('fields').disabled,true);
  request.resolve(response({...defaults,interval:2})); await saved;
  assert.equal(el('fields').disabled,false);
  assert.equal(el('message').textContent,'Saved');
});
test('late polls cannot overwrite a successful save and connection failure is retryable',async()=>{
  const b=browser(); const el=b.enter(true);
  b.requests[0].resolve(response()); await settle();
  b.timers.shift()(); // old poll remains pending while saving
  el('enabled').checked=false;
  const saved=el('form').handlers.submit({preventDefault(){}});
  b.requests[2].resolve(response({...defaults,enabled:false})); await saved;
  b.requests[1].reject(new Error('old request failed')); await settle();
  assert.equal(el('error').textContent,'');
  b.timers.shift()();
  b.requests[3].reject(new Error('offline')); await settle();
  assert.equal(el('error').textContent,'Connection error');
  assert.equal(el('fields').disabled,true);
  b.timers.shift()(); b.requests[4].resolve(response()); await settle();
  assert.equal(el('fields').disabled,false);
});
