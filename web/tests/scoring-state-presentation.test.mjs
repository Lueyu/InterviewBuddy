import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import {act,create} from 'react-test-renderer';
import {MemoryRouter} from 'react-router-dom';
import { ExamReviewPane } from '../src/interview/exam/ExamReviewPane.tsx';
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const content=node=>node==null?'':typeof node==='string'||typeof node==='number'?String(node):Array.isArray(node)?node.map(content).join(' '):content(node.children);
const text=tree=>content(tree.toJSON());
const frozen={rubric:{rubric_version:'rubric-fixed-v2',calibration_status:'AI_DRAFT',max_points:5,criteria:[{criterion_id:'c1',title:'Frozen retry boundary'}]}};
const staleFeedback={judge_reasoning:'Stale reasoning must stay hidden',hit_points:[],missed_points:[],next:'Stale next action',followups:[{kind:'Boundary',question:'Stale followup question',why:'Stale followup reason'}]};
const question={order_no:1,short_code:'PENDING-1',title:'Explain the boundary',qtype:'open',frozen,answer:{text_answer:'The user original answer.',points:null,max_points:5,verdict:null,feedback:staleFeedback}};
const report={id:93,title:'Durable grading fixture',kind:'bank_exam',status:'SCORING',score:null,gained_points:null,total_points:0,questions:[question],summary:{},diagnosis_deep:{per_question:{'1':{why:'Stale deep explanation',how:'Stale deep advice'}}}};
test.beforeEach(()=>{const values=new Map();globalThis.localStorage=globalThis.sessionStorage={getItem:k=>values.get(k)??null,setItem:(k,v)=>values.set(k,v),removeItem:k=>values.delete(k)};});
async function mount(value){globalThis.fetch=async()=>Response.json(value);let tree;await act(async()=>{tree=create(React.createElement(MemoryRouter,{initialEntries:['/exam/diagnosis/report?id=93'],future:{v7_startTransition:true,v7_relativeSplatPath:true}},React.createElement(ExamReviewPane,{examId:93,initialReport:value,activeOrderNo:1})));await flush();});return tree;}
async function close(tree){await act(async()=>tree.unmount());}

for (const [status, step, expected, absent] of [
  ['QUEUED', 'QUEUED', /正在排队/, /正在逐题评分/],
  ['RUNNING', 'QUEUED', /正在排队/, /正在逐题评分/],
  ['RUNNING', 'RUNNING', /正在逐题评分/, /正在排队/],
  ['RUNNING', 'RETRY_WAIT', /自动重试/, /正在逐题评分/],
  ['RETRY_WAIT', 'RETRY_WAIT', /自动重试/, /正在逐题评分/],
]) {
  test('report describes the actual pending question state ' + status + ' / ' + step, async () => {
    const task = {
      id: 5, status, completed_count: 0, total_count: 1, can_retry: false,
      questions: [{ order_no: 1, status: step, can_retry: false }],
    };
    const tree = await mount({ ...report, scoring_task: task });
    try {
      assert.match(text(tree), expected);
      assert.doesNotMatch(text(tree), absent);
      assert.doesNotMatch(text(tree), /QUEUED|RETRY_WAIT|RUNNING|重试评分|Stale/);
    } finally {
      await close(tree);
    }
  });
}

for(const status of ['QUEUED','RUNNING','RETRY_WAIT','FAILED','NEEDS_REVIEW'])test(`${status} is a current scoring state, not missing historical evidence or an evaluation`,async()=>{
 const task={id:5,status,completed_count:0,total_count:1,can_retry:status==='FAILED',questions:[{order_no:1,status,can_retry:status==='FAILED',error:status==='FAILED'?{message:'Safe provider timeout'}:null}]};
 const tree=await mount({...report,status:status==='FAILED'?'SCORING_FAILED':status==='NEEDS_REVIEW'?'NEEDS_REVIEW':'SCORING',scoring_task:task,questions:[status==='FAILED'?{...question,answer:{...question.answer,points:3,verdict:'PARTIAL'}}:question]});try{const output=text(tree);assert.doesNotMatch(output,/Stale/);assert.match(output,/尚未有效评分|后台评分进行中|评分失败|需要人工|报告尚未生成/);assert.match(output,/The user original answer/);assert.match(output,/Frozen retry boundary/);assert.match(output,/rubric-fixed-v2/);assert.doesNotMatch(output,/历史记录未保存|没有逐项引用|命中要点|缺失要点|Stale/);assert.doesNotMatch(output,/3\s*\/\s*5/);}finally{await close(tree);}
});

test('a successful zero-score question keeps its real feedback while another question waits',async()=>{
 const success={...question,answer:{...question.answer,points:0,verdict:'WRONG',judge_version:'judge-v2',feedback:{judge_reasoning:'Real completed zero-score reasoning',hit_points:[],missed_points:['Actual missed mechanism']}}};
 const tree=await mount({...report,questions:[success,{...question,order_no:2}],diagnosis_deep:null,scoring_task:{id:5,status:'RUNNING',completed_count:1,total_count:2,can_retry:false,questions:[{order_no:1,status:'SUCCEEDED',can_retry:false},{order_no:2,status:'RUNNING',can_retry:false}]}});try{assert.match(text(tree),/Real completed zero-score reasoning/);assert.match(text(tree),/Actual missed mechanism/);assert.match(text(tree),/本题尚未有效评分|后台评分进行中/);assert.doesNotMatch(text(tree),/Stale reasoning/);}finally{await close(tree);}
});

test('a succeeded status without a valid numeric result cannot display evaluation content',async()=>{
 const tree=await mount({...report,scoring_task:{id:5,status:'RUNNING',completed_count:1,total_count:1,can_retry:false,questions:[{order_no:1,status:'SUCCEEDED',can_retry:false}]}});try{assert.match(text(tree),/本题尚未有效评分|后台评分进行中/);assert.doesNotMatch(text(tree),/Stale|命中要点|缺失要点/);}finally{await close(tree);}
});

test('a genuinely completed historical result retains its historical evidence limitation',async()=>{
 const tree=await mount({...report,status:'COMPLETED',score:60,total_points:5,gained_points:3,diagnosis_deep:null,questions:[{...question,frozen:null,answer:{text_answer:'Historical original answer',points:3,max_points:5,verdict:'PARTIAL',feedback:{hit_points:['Legacy satisfied point'],missed_points:['Legacy missing point']}}}]});try{assert.match(text(tree),/Legacy satisfied point/);assert.match(text(tree),/Legacy missing point/);assert.match(text(tree),/历史记录未保存|没有逐项引用/);assert.doesNotMatch(text(tree),/本题尚未有效评分/);}finally{await close(tree);}
});

test('partial criterion credit shows saved positive evidence without calling it a passing anchor or rounding percentage to integer',async()=>{
 const feedback={hit_points:[],missed_points:['Frozen retry boundary'],strengths:['The answer notices interruption.'],criterion_scores:[{criterion_id:'c1',title:'Frozen retry boundary',score:1,max_score:4,answer_quotes:['The user original answer.'],satisfied_anchors:['c1:1'],missing_points:['Define what was already delivered.'],reasoning_summary:'A useful observation is present but the contract is incomplete.',why_not_higher:'No explicit terminal event.'}]};
 const tree=await mount({...report,status:'COMPLETED',score:13.8,total_points:5,gained_points:0.6875,diagnosis_deep:null,questions:[{...question,answer:{...question.answer,points:0.6875,verdict:'WRONG',judge_version:'judge-v2',feedback}}]});try{const output=text(tree);assert.match(output,/13\.8(?:\s*分|%)/);assert.doesNotMatch(output,/14(?:\s*分|%)|没有记录明确的正确要点/);assert.match(output,/已有部分依据/);assert.match(output,/The answer notices interruption/);assert.match(output,/The user original answer/);assert.equal(tree.root.findAllByType('b').some(node=>node.children.join('')==='命中要点：'),false);assert.match(output,/0\.7\/5/);assert.doesNotMatch(output,/0\.6875/);}finally{await close(tree);}
});
