import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { test } from 'node:test';
import ts from 'typescript';
import { ref, computed } from 'vue';
const read = name => readFileSync(new URL(`../src/admin/${name}`, import.meta.url), 'utf8');
function functions(source, names, ctx) {
  const ast = ts.createSourceFile('view.ts', source.split('</script>')[0].replace(/<script[^>]*>/, ''), ts.ScriptTarget.Latest, true);
  const selected = ast.statements.filter(n => ts.isFunctionDeclaration(n) && names.includes(n.name?.text)).map(n => n.getText(ast)).join('\n');
  runInNewContext(ts.transpile(selected), ctx); return ctx;
}
function tasks(request) {
  const ctx = { URLSearchParams, Error, requestVersion:0, loading:ref(false),errorText:ref(''),page:ref(1),pageSize:ref(20),total:ref(0),tasks:ref([]),counts:ref({}),
    filterStatus:ref(''), filterKind:ref(''),filterSource:ref(''),filterQuery:ref(''),appliedFilters:ref({status:'',kind:'',source:'',query:''}),api:{request} };
  return functions(read('views/TasksView.vue'), ['loadTasks','onPageChange','onSizeChange','onFilterChange','resetFilters'],ctx);
}
test('paging and refresh use applied filters, pending input does not leak into requests',async()=>{
  const urls=[];const s=tasks(async url=>{urls.push(url);return {items:[],total:50,counts:{}};});
  s.filterQuery.value=' alpha ';s.onFilterChange();await new Promise(r=>setImmediate(r));
  s.filterQuery.value='not applied';s.page.value=2;await s.loadTasks();
  assert.match(urls[1],/offset=20/);assert.match(urls[1],/query=alpha/);assert.doesNotMatch(urls[1],/not/);
  s.pageSize.value=50;s.onSizeChange();assert.equal(s.page.value,1);
  s.resetFilters();assert.equal(s.appliedFilters.value.query,'');assert.equal(s.filterQuery.value,'');
});
test('stale task responses cannot overwrite current results or clear its spinner',async()=>{
  const waits=[];const s=tasks(()=>new Promise(resolve=>waits.push(resolve)));
  const first=s.loadTasks(),second=s.loadTasks();waits[0]({items:[{id:'old'}],total:1,counts:{}});await first;
  assert.equal(s.loading.value,true);assert.equal(s.tasks.value.length,0);
  waits[1]({items:[{id:'new'}],total:1,counts:{}});await second;assert.equal(s.tasks.value[0].id,'new');assert.equal(s.loading.value,false);
});
test('task failure preserves data and exposes retry error',async()=>{
  const s=tasks(async()=>{throw Error('offline');});s.tasks.value=[{id:'cached'}];await s.loadTasks();
  assert.equal(s.tasks.value[0].id,'cached');assert.equal(s.errorText.value,'offline');assert.equal(s.loading.value,false);
});
test('draft guard blocks cancelled navigation and only resets baseline after confirmed discard',async()=>{
  const state=ref('initial');let accept=false,leaving,updating;
  const ctx={ref,computed, onMounted:()=>{},onBeforeUnmount:()=>{},onBeforeRouteLeave:f=>leaving=f,onBeforeRouteUpdate:f=>updating=f,
    ElMessageBox:{confirm:async()=>{if(!accept)throw Error('cancel');}}};
  const source=read('composables/useDraftGuard.ts').replace(/^import .*;\n/gm,'').replace('export function','function');
  runInNewContext(ts.transpile(source),ctx);
  const g=ctx.useDraftGuard(()=>state.value,()=>{state.value='initial';},to=>to.retain);g.markSaved();state.value='edited';
  assert.equal(g.dirty.value,true);assert.equal(await leaving({retain:false}),false);assert.equal(state.value,'edited');
  assert.equal(await updating({retain:true}),true);assert.equal(g.dirty.value,true);
  accept=true;assert.equal(await leaving({retain:false}),true);assert.equal(g.dirty.value,false);
});
test('create user validates first, prevents duplicate submit and preserves comma/space in password',async()=>{
  const calls=[];const ctx={busy:ref(null),createForm:ref({validate:async()=>true}),newUser:{display_name:' Name ',username:' test ',password:' a,b pass '},creating:ref(true),
    api:{request:async(...args)=>{calls.push(args);return {};}},withToastStatus:async f=>f(),ElMessage:{success:()=>{}},emit:()=>{},load:async()=>{}};
  functions(read('views/UsersView.vue'),['createUser'],ctx);await ctx.createUser();
  assert.deepEqual(JSON.parse(calls[0][1].body),{display_name:'Name',username:'test',password:' a,b pass '});assert.equal(ctx.newUser.password,'');
  ctx.busy.value='new';await ctx.createUser();assert.equal(calls.length,1);
  ctx.busy.value=null;ctx.createForm.value.validate=async()=>{throw Error();};await ctx.createUser();assert.equal(calls.length,1);
});
test('module tabs wrap with arrows and support Home/End focus',async()=>{
  const events=[],focused=[];const ctx={props:{tabs:[{key:'a'},{key:'b'},{key:'c'}]},emit:(_,key)=>events.push(key),nextTick:async()=>{},root:ref({querySelectorAll:()=>[0,1,2].map(i=>({focus:()=>focused.push(i),scrollIntoView:()=>{}}))})};
  functions(read('components/ui/ModuleTabs.vue'),['move'],ctx);
  const key=k=>({key:k,preventDefault:()=>{}});await ctx.move(key('ArrowLeft'),0);await ctx.move(key('Home'),2);await ctx.move(key('End'),0);
  assert.deepEqual(events,['c','a','c']);assert.deepEqual(focused,[2,0,2]);
});

test('cached pages move actions into the Tab row without leaving stale or duplicate buttons', async () => {
  const vue = await import('vue');
  const { parse, compileScript } = await import('vue/compiler-sfc');
  const descriptor = parse(read('components/ui/PageHeader.vue')).descriptor;
  const compiled = compileScript(descriptor, { id: 'page-header-test', inlineTemplate: true }).content;
  const sandbox = { exports: {}, require: name => { assert.equal(name, 'vue'); return vue; } };
  runInNewContext(ts.transpileModule(compiled, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, sandbox);
  const Header = sandbox.exports.default;
  const node = (type, text = '') => ({ type, text, children: [], parent: null });
  const target = node('target'), root = node('root');
  const detach = child => { if (child.parent) child.parent.children.splice(child.parent.children.indexOf(child), 1); child.parent = null; };
  const renderer = vue.createRenderer({
    createElement: type => node(type), createText: text => node('text', text), createComment: text => node('comment', text),
    insert(child, parent, anchor) { detach(child); child.parent = parent; const index = anchor ? parent.children.indexOf(anchor) : -1; parent.children.splice(index < 0 ? parent.children.length : index, 0, child); },
    remove: detach, setText: (el, text) => { el.text = text; }, setElementText: (el, text) => { el.text = text; el.children = []; },
    parentNode: el => el.parent, nextSibling: el => el.parent?.children[el.parent.children.indexOf(el) + 1] ?? null,
    patchProp() {}, querySelector: selector => { assert.equal(selector, '#module-tab-actions'); return target; },
  });
  const current = ref('A');
  const page = label => vue.defineComponent({ setup: () => () => vue.h(Header, { title: '不显示的标题' }, {
    actions: () => vue.h('button', label), description: () => vue.h('p', '不显示的描述'),
  }) });
  const pages = { A: page('保存A'), B: page('新建B') };
  const app = renderer.createApp({ setup: () => () => vue.h(vue.KeepAlive, null, { default: () => vue.h(pages[current.value]) }) });
  const buttons = el => [...(el.type === 'button' ? [el.text] : []), ...el.children.flatMap(buttons)];
  app.mount(root); await vue.nextTick();
  assert.deepEqual(buttons(target), ['保存A']); assert.deepEqual(buttons(root), []);
  current.value = 'B'; await vue.nextTick(); assert.deepEqual(buttons(target), ['新建B']);
  current.value = 'A'; await vue.nextTick(); assert.deepEqual(buttons(target), ['保存A']);
  app.unmount(); await vue.nextTick(); assert.deepEqual(buttons(target), []);
});
