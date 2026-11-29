const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {createRequire} = require('node:module');
const local = createRequire(path.resolve(__dirname, '../frontend/package.json'));
const ts = local('typescript');
const cache = new Map();
function load(file) {
  file = path.resolve(__dirname, '../frontend/src', file);
  if (cache.has(file)) return cache.get(file).exports;
  const module = { exports: {} }; cache.set(file, module);
  const output = ts.transpileModule(fs.readFileSync(file, 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true } }).outputText;
  const requireModule = name => { if (name.endsWith('.css')) return {}; if (!name.startsWith('.')) return local(name); const base = path.resolve(path.dirname(file), name); const target = ['', '.ts', '.tsx'].map(extension => base + extension).find(value => fs.existsSync(value) && fs.statSync(value).isFile()); if (!target) throw new Error('Module missing: ' + name); return load(path.relative(path.resolve(__dirname, '../frontend/src'), target)); };
  vm.runInThisContext('(function(require,module,exports){' + output + '\n})', { filename: file })(requireModule, module, module.exports);
  return module.exports;
}
const registry = load('workspace/pageRegistry.ts');
function browser(url) {
  const calls = []; let current = new URL(url);
  global.window = { get location() { return current; }, history: { pushState(_s,_t,url) { current = new URL(url,current); calls.push(['push',current.href]); }, replaceState(_s,_t,url) { current = new URL(url,current); calls.push(['replace',current.href]); } }, dispatchEvent(event) { calls.push(['event',event.type]); } };
  global.CustomEvent = class { constructor(type, options) { this.type=type; this.detail=options?.detail; } };
  return {calls,get url(){return current;}};
}
test('registry exposes all 15 destinations exactly once', () => { assert.equal(registry.registeredPages.length,15); assert.equal(new Set(registry.registeredPages.map(x=>x.id)).size,15); for(const page of registry.registeredPages) assert.equal(registry.validPage(page.id),page.id); });
test('unrecognized pages fall back safely without accepting route-like strings',()=> { for(const value of [null,'','unknown','../../settings','javascript:alert(1)']) assert.equal(registry.validPage(value),'overview'); });
test('deep links restore project and section without consuming bootstrap token',()=>{ const env=browser('http://127.0.0.1:8765/?page=editor&project=p1&section=s1#token=local-bootstrap'); assert.deepEqual(registry.readPageAddress(),{page:'editor',pid:'p1',sectionId:'s1'}); assert.equal(env.url.hash,'#token=local-bootstrap'); });
test('navigation preserves unrelated query and bootstrap state while updating page',()=>{const env=browser('http://127.0.0.1:8765/?page=editor&project=p1&section=s1&mode=local#token=x');registry.writePageAddress('references','p2');assert.equal(env.url.searchParams.get('page'),'references');assert.equal(env.url.searchParams.get('project'),'p2');assert.equal(env.url.searchParams.get('mode'),'local');assert.equal(env.url.searchParams.has('section'),false);assert.equal(env.url.hash,'#token=x');assert.equal(env.calls[0][0],'push');});
test('replacing identical address never adds duplicate history',()=>{const env=browser('http://127.0.0.1:8765/?page=overview&project=p1');registry.writePageAddress('overview','p1');assert.equal(env.calls.length,0);registry.writePageAddress('models','p1',true);assert.equal(env.calls[0][0],'replace');});
const coordinator=load('editor/saveCoordinator.ts');
test('navigation waits for dirty writer to save before switching',async()=>{browser('http://127.0.0.1/');let dirty=true,finish;const events=[];const unregister=coordinator.registerWriter('test-editor',{dirty:()=>dirty,flush:()=>new Promise(resolve=>{finish=()=>{dirty=false;events.push('saved');resolve(true)}})});coordinator.navigateAfterSave(()=>events.push('navigated'));assert.deepEqual(events,[]);finish();await new Promise(resolve=>setImmediate(resolve));assert.deepEqual(events,['saved','navigated']);unregister();});
test('failed save leaves the current page and emits a recovery event',async()=>{const env=browser('http://127.0.0.1/?page=editor');let navigated=false;const unregister=coordinator.registerWriter('test-failed',{dirty:()=>true,flush:async()=>false});coordinator.navigateAfterSave(()=>{navigated=true;});await new Promise(resolve=>setImmediate(resolve));assert.equal(navigated,false);assert.ok(env.calls.some(x=>x[1]==='paper-navigation-blocked'));assert.equal(env.url.searchParams.get('page'),'editor');unregister();});
const React=local('react');const {renderToStaticMarkup:render}=local('react-dom/server');
test('sidebar makes every project page directly discoverable',()=>{const Navigation=load('workspace/WorkbenchNavigation.tsx').default;const html=render(React.createElement(Navigation,{page:'editor',onNavigate(){}}));for(const page of registry.registeredPages.filter(p=>!['models','settings'].includes(p.id)))assert.ok(html.includes('aria-label="'+page.title+'"'),page.title);assert.ok(html.includes('aria-current="page"'));});
test('loading and failure are explicit and never render a false empty result',()=>{const State=load('ui/ResourceState.tsx').default;const loading=render(React.createElement(State,{loading:true,label:'正在读取论文章节…'}));assert.ok(loading.includes('role="status"'));assert.ok(!loading.includes('还没有'));const error=render(React.createElement(State,{loading:true,error:'请求失败',onRetry(){}}));assert.ok(error.includes('role="alert"'));assert.ok(error.includes('重新读取'));assert.ok(!error.includes('resource-skeleton'));});
test('task tabs expose one active stop and matched panel relationships',()=>{const Tabs=load('ui/SectionTabs.tsx').default;const html=render(React.createElement(Tabs,{id:'test',label:'测试任务',value:'b',onChange(){},tabs:[{id:'a',label:'资料'},{id:'b',label:'正文'}]}));assert.equal((html.match(/tabindex="0"/g)||[]).length,1);assert.ok(html.includes('aria-controls="test-panel-b"'));assert.ok(html.includes('aria-selected="true"'));});
