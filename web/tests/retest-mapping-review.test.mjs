import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import {act,create} from 'react-test-renderer';
import RetestMappingReview from '../src/components/RetestMappingReview.tsx';
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const text=tree=>JSON.stringify(tree.toJSON());
const button=(tree,label)=>tree.root.findAllByType('button').find(n=>n.children.join('').includes(label));
async function mount(){let tree;await act(async()=>{tree=create(React.createElement(RetestMappingReview,{questionId:999}));await flush();});return tree;}
async function close(tree){await act(async()=>tree.unmount());}
test('mapping review opens without loading the answer and requires an explicit approval', async () => {
 const calls = [];
 const criterion = {criterion_id:'c1',title:'Retrieval evaluation',behavior_key:null,behavior_version:null,reviewed_at:null};
 globalThis.fetch = async (url, options) => {
   const path = new URL(url).pathname;
   const body = options.body ? JSON.parse(options.body) : null;
   calls.push({ path, method: options.method, body });
   if (options.method === 'PUT') return Response.json({ ...criterion, behavior_key: body.behavior_key, behavior_version: body.behavior_version });
   if (options.method === 'DELETE') return new Response(null, { status: 204 });
   return Response.json({ question_id: 999, rubric_version: 'rubric-v1', reviewable: true, criteria: [criterion] });
 };
 const tree = await mount();
 try {
   assert.match(text(tree), /Retrieval evaluation/);
   assert.ok(button(tree, '确认并批准映射').props.disabled);
   assert.ok(calls.every(({path}) => path === '/api/v1/retest-mappings/999'), 'review must not fetch an answer');
   assert.ok(!calls.some(({method}) => method === 'PUT'));
   const keyInput = tree.root.findByProps({ placeholder: 'rag.retrieval-metrics' });
   await act(async () => { keyInput.props.onChange({ target: { value: 'rag.retrieval-metrics' } }); });
   await act(async () => { await tree.root.findByType('form').props.onSubmit({ preventDefault() {} }); });
   assert.deepEqual(calls.find(({method}) => method === 'PUT').body, {
     rubric_version: 'rubric-v1', behavior_key: 'rag.retrieval-metrics', behavior_version: 1, confirm: true,
   });
   assert.match(text(tree), /已批准映射/);
   await act(async () => { await button(tree, '撤销映射').props.onClick(); });
   assert.match(text(tree), /已撤销映射/);
 } finally { await close(tree); }
});

test('revoke an exact historical mapping when the current rubric cannot be reviewed', async () => {
 const calls = [];
 globalThis.fetch = async (url, { method }) => {
   const target = new URL(url);
   calls.push({ target, method });
   if (method === 'DELETE') return new Response(null, { status: 204 });
   return Response.json({
     question_id: 999, rubric_version: 'new', reviewable: false, criteria: [],
     historical_mappings: [
       { criterion_id: 'c1', rubric_version: 'legacy/v1', behavior_key: 'rag.legacy', behavior_version: 1 },
       { criterion_id: 'c1', rubric_version: 'legacy/v2', behavior_key: 'rag.legacy', behavior_version: 2 },
     ],
   });
 };
 const tree = await mount();
 try {
   assert.match(text(tree), /当前评分标准未开放映射审核/);
   assert.match(text(tree), /legacy\/v1/);
   assert.ok(!button(tree, '确认并批准映射'));
   assert.ok(!calls.some(({ method }) => method === 'DELETE'));
   await act(async () => { await button(tree, '撤销历史映射').props.onClick(); });
   const { target } = calls.find(({ method }) => method === 'DELETE');
   assert.ok(target.pathname.endsWith('/retest-mappings/999/c1'));
   assert.equal(target.searchParams.get('rubric_version'), 'legacy/v1');
   assert.match(text(tree), /已撤销历史映射/);
   assert.ok(button(tree, '撤销历史映射'));
 } finally { await close(tree); }
});
