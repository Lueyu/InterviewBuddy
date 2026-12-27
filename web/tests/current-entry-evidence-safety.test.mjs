import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import {act,create} from 'react-test-renderer';
import {MemoryRouter,Routes,Route} from 'react-router-dom';
import {api,selectWorkspace} from '../src/api/client.ts';
import Chat from '../src/interview/chat/ChatWorkspace.tsx';
import { TwinProfile as Twin } from '../src/interview/settings/TwinProfile.tsx';
import { LEGACY_REDIRECTS } from '../src/interview/routes.ts';
import Exam from '../src/interview/exam/ExamWorkspace.tsx';
import {ExamReviewPane} from '../src/interview/exam/ExamReviewPane.tsx';
import {Materials} from '../src/interview/library/Collections.tsx';
import Questions from '../src/interview/library/Questions.tsx';
const flush=()=>new Promise(resolve=>setTimeout(resolve,20));
const text=n=>n==null?'':typeof n==='string'||typeof n==='number'?String(n):Array.isArray(n)?n.map(text).join(' '):text(n.children);
const storage=()=>{const map=new Map();return {getItem:k=>map.get(k)??null,setItem:(k,v)=>map.set(k,String(v)),removeItem:k=>map.delete(k)}};
function environment(t){
 const names=['localStorage','sessionStorage','window','document','fetch']; const saved=Object.fromEntries(names.map(n=>[n,Object.getOwnPropertyDescriptor(globalThis,n)]));
 globalThis.localStorage=storage();globalThis.sessionStorage=storage();
 const viewport=Object.assign(new EventTarget(),{localStorage,sessionStorage,navigator:{language:'zh-CN'},location:{search:'',pathname:'/chat',hash:''},matchMedia:()=>Object.assign(new EventTarget(),{matches:false}),requestAnimationFrame:f=>setTimeout(f,0),setTimeout,clearTimeout,innerWidth:1440});
 Object.defineProperty(globalThis,'window',{value:viewport,configurable:true,writable:true});
 Object.defineProperty(globalThis,'document',{value:{documentElement:{dataset:{},style:{setProperty(){},removeProperty(){}}},body:{style:{}},addEventListener(){},removeEventListener(){},querySelector(){return null;}},configurable:true,writable:true});
 selectWorkspace('personal');
 t.cleanupEnvironment=()=>{for(const n of names){if(saved[n])Object.defineProperty(globalThis,n,saved[n]);else delete globalThis[n];}};
}
async function mount(Component,path='/',props={}){let tree;await act(async()=>{tree=create(React.createElement(MemoryRouter,{initialEntries:[path],future:{v7_startTransition:true,v7_relativeSplatPath:true}},React.createElement(Routes,null,...(Component===Questions?[React.createElement(Route,{key:'exam',path:'/exam',element:React.createElement(Exam)})]:[]),React.createElement(Route,{path:path==='/chat/42'?'/chat/:sessionId':'*',element:React.createElement(Component,props)}))));await flush();});return tree;}
const entries=[
 ['Dashboard',Chat,'/chat',{},'/packs'],
 ['Profile',Twin,'/twin',{},'/twin/profile'],
 ['ProfileDetail',Twin,LEGACY_REDIRECTS['/competency'],{},'/twin/profile'],
 ['ExamCenter',Exam,'/exam',{},'/exams'],
 ['DiagnosisReport',ExamReviewPane,'/exam/93/report',{examId:93},'/exams/93/report'],
 ['Learning',Chat,'/chat/42',{},'/study/sessions/42'],
 ['LearningTask',Materials,'/library/materials',{},'/study/notes'],
];
for(const [old,Component,path,props,endpoint] of entries)test(`${old} never substitutes demo evidence while real data is unavailable`,async t=>{
 environment(t);const calls=[];
 globalThis.fetch=async(url,options={})=>{const target=new URL(String(url),'http://fixture');const workspace=options.headers?.['X-Workspace'];calls.push({path:target.pathname,workspace});return Response.json({detail:'PERSONAL_OUTAGE_SENTINEL'}, {status:503});};
 const tree=await mount(Component,path,props);t.after(async()=>{await act(async()=>tree.unmount());t.cleanupEnvironment();});
 assert.ok(calls.some(c=>c.path.includes(endpoint)),`${old} must actually try its personal data endpoint: ${JSON.stringify(calls)}`);
 assert.ok(calls.filter(c=>c.path.includes(endpoint)).every(c=>c.workspace==='personal'),'targeted outage must belong to the personal workspace');
 assert.ok(calls.every(c=>c.workspace!=='demo'),'must not request demo evidence after personal failure');
 if (old === 'ProfileDetail') {
   assert.equal(path, '/twin');
   assert.equal(tree.root.findAll(n => String(n.props['data-testid'] ?? '').startsWith('twin-domain-row-')).length, 0);
   assert.doesNotMatch(text(tree.toJSON()), /独立证据覆盖\s*\d+\s*\/\s*\d+|掌握度\s*\d+\/3/);
 }
 const output=text(tree.toJSON());if(old==='Dashboard')assert.match(output,/今天想练哪一段项目或追问/,'new chat stays an empty start view');else assert.match(output,/PERSONAL_OUTAGE_SENTINEL|加载数字分身档案失败/,'must visibly surface personal data failure');
 assert.doesNotMatch(output,/演示数据|Demo data|DEMO_EVIDENCE_SENTINEL|核心架构链路与状态机边界均有实测代码与量化指标支撑/);
 assert.equal(tree.root.findAll(n=>String(n.props['data-testid']??'').startsWith('review-question-card-')).length,0,'no fabricated graded question');
});
const item={id:999,short_code:'SERVER-CODE',title:'Synthetic reference fixture',qtype:'short_answer',topic:'rag',difficulty:2,source_type:'USER_PRIVATE',status:'APPROVED',tags:[]};
async function bank(t,detail){environment(t);const calls=[];globalThis.fetch=async(url,options={})=>{const path=new URL(String(url),'http://fixture').pathname;calls.push({path,options});if(path.endsWith('/bank'))return Response.json({items:[item],total:1});if(path.endsWith('/bank/SERVER-CODE'))return detail();return Response.json({items:[]});};const tree=await mount(Questions,'/library/questions');t.after(async()=>{await act(async()=>tree.unmount());t.cleanupEnvironment();});return {tree,calls};}
const button=(tree,label)=>tree.root.findAllByType('button').find(n=>text(n.children).includes(label));
test('a failed reference exposure write cannot reveal a bundled answer',async t=>{const {tree,calls}=await bank(t,()=>Response.json({detail:'Exposure storage unavailable',answer_html:'UNCOMMITTED_REFERENCE_SENTINEL'},{status:503}));await act(async()=>{button(tree,'参考讲解').props.onClick();await flush();});assert.ok(calls.some(c=>c.path.endsWith('/bank/SERVER-CODE')));assert.match(text(tree.toJSON()),/Exposure storage unavailable/);assert.doesNotMatch(text(tree.toJSON()),/UNCOMMITTED_REFERENCE_SENTINEL/);});
test('starting a question with its server numeric id never fetches reference material',async t=>{
 const {tree,calls}=await bank(t,()=>Response.json({answer_html:'REFERENCE_MUST_NOT_BE_PREFETCHED'}));
 const entry=tree.root.findAllByType('a').find(n=>text(n.children).includes('从题库抽题'));
 assert.ok(entry,'current bank practice entry must exist');assert.equal(entry.props.href,'/exam');
 await act(async()=>{entry.props.onClick({button:0,preventDefault(){},defaultPrevented:false});await flush();});
 assert.equal(tree.root.findAllByProps({'data-testid':'hub-exam-stage'}).length,1,'must really navigate to current exam configuration');
 assert.equal(calls.some(c=>c.path.endsWith('/bank/SERVER-CODE')),false,'entering practice must not prefetch reference');
 // The current flow delegates numeric question selection to the exam configuration/server;
 // this test must never pretend that an obsolete per-question button was clicked.
});
test('a successful reference read explains its effect on independent verification',async t=>{const {tree}=await bank(t,()=>Response.json({id:999,answer_html:'Recorded reference sentinel'}));await act(async()=>{button(tree,'参考讲解').props.onClick();await flush();});assert.match(JSON.stringify(tree.toJSON()),/Recorded reference sentinel/);assert.match(text(tree.toJSON()),/该题族不再用于未辅助独立复测|不再.*独立.*复测|影响.*独立.*判定/);});

for (const mobile of [true, false]) test('assessment history waits for the list response before showing an empty state on ' + (mobile ? 'phone' : 'desktop'), async t => {
  environment(t);
  window.matchMedia = () => Object.assign(new EventTarget(), {matches: mobile});
  let resolveHistory;
  const pending = new Promise(resolve => { resolveHistory = resolve; });
  globalThis.fetch = async url => new URL(String(url), 'http://fixture').pathname.endsWith('/exams')
    ? pending : Response.json({items: []});
  const tree = await mount(Exam, '/exam');
  t.after(async () => { await act(async () => tree.unmount()); t.cleanupEnvironment(); });
  const loadingStatus = () => tree.root.findAllByProps({role: 'status'}).find(n => /正在读取测评记录|Loading assessment history/.test(String(n.props['aria-label'] ?? text(n.children))));
  assert.ok(loadingStatus(), 'should show loading skeleton while fetching history');
  assert.doesNotMatch(text(tree.toJSON()), /完成首套速测|Completed quick tests/);
  await act(async () => {
    resolveHistory(Response.json({history: [{id: 314, status: 'COMPLETED', title: '事务控制', interview_agent: true}]}));
    await flush();
  });
  assert.equal(loadingStatus(), undefined);
  assert.ok(tree.root.findAllByType('a').some(link => link.props.href === '/exam/314/report'));
  assert.equal(tree.root.findAllByProps({'data-testid': 'resume-active-exam-btn'}).length, 0);
});
