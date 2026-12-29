// Local counterexamples. No tools, network requests, agents or permissions are activated.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { admissionRevision } from '../../unharness/admission.ts';

const hash = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
const base = {
  tenantId:'local', projectId:'demo', contractId:'standalone', requestId:'check1', operation:'check',
  repositories:[{ name:'sample/repo', base:'a'.repeat(40), head:'b'.repeat(40), mergeTree:'c'.repeat(40) }],
  contracts:[], requiredChecks:['isolated-component', 'isolated-composition'],
  ...Object.fromEntries(['inputDigest','packDigest','policyDigest','scopeDigest','allowedDiffDigest',
    'artifactDigest','provenanceDigest','dependenciesDigest','compositionDigest',
    'destinationsDigest','environmentDigest'].map(k=>[k,hash(k)]))
};

// 'verified' here represents a test fixture supplied by the observer.
// A published table or a requested configuration alone cannot supply it.
const reference = {adapter:'fixture-a', adapterVersion:'1', model:'model-a', skill:'s1',
  verified:true, budgetUnit:'turn', budgetScope:'whole-task', limit:3,
  controls:['read','test'], channels:['local'], environment:'desktop', capture:'counts-only'};

function project(row) {
  const {adapter,adapterVersion,model,skill,verified,budgetUnit,budgetScope,limit,
    controls,channels,environment,capture} = row;
  return {...base, compositionDigest:hash([adapter,adapterVersion,model,skill]),
    scopeDigest:hash([verified,budgetUnit,budgetScope,limit,[...controls].sort()]),
    destinationsDigest:hash([[...channels].sort(),capture]),environmentDigest:hash(environment)};
}

function allows(row) {
  return row.verified === true && row.budgetUnit === 'turn' && row.budgetScope === 'whole-task'
    && Number.isSafeInteger(row.limit) && row.limit > 0 && row.limit <= 3
    && row.controls.includes('test') && row.controls.every(tool => reference.controls.includes(tool))
    && row.channels.includes('local') && row.channels.every(c=>reference.channels.includes(c))
    && row.capture === 'counts-only';
}

test('AT-46: same stated number does not guarantee the same control',()=>{
  for (const partial of [{verified:false}, {budgetUnit:'step'}, {budgetScope:'per-invocation'},
                         {limit:4}, {limit:null}, {controls:['read']}, {controls:['test','write']}])
    assert.equal(allows({...reference,...partial}),false);
  assert.equal(allows({...reference,adapter:'fixture-b',controls:['test'],limit:2}),true);
});

test('AT-23/37: optional telemetry, uploads and package lookup are separate from local tool rights',()=>{
  for (const route of ['traces','model-api','dependency-lookup']) {
    const changed={...reference,channels:['local',route]};
    assert.equal(allows(changed),false);
  }
  assert.equal(allows({...reference,capture:'raw-content'}),false);
  assert.equal(allows(reference),true);
});

test('AT-39/46: bind observed adapter, model, skill and scope into the existing admission inputs',()=>{
  const id = admissionRevision(project(reference));
  for (const change of [{adapter:'fixture-b'}, {adapterVersion:'2'}, {model:'model-b'},
                        {skill:'s2'}, {budgetUnit:'step'}, {capture:'raw-content'},
                        {channels:['local','traces']}, {environment:'hosted'}]){
    // Arbitrary properties do not affect the existing revision. Map to known fields.
    assert.equal(admissionRevision({...base, ...change}),admissionRevision(base));
    assert.notEqual(admissionRevision(project({...reference,...change})),id);
  }
  assert.equal(admissionRevision(project({...reference,controls:['test','read']})),id);
});

test('AT-49/65: faster replies can yield fewer distinct usable results before a deadline',()=>{
  const expected=new Set(['job1','job2','job3','job4']);
  const count = rows => new Set(rows.filter(([id,t,valid,received]) =>
    expected.has(id) && t<=60 && valid && received).map(([id])=>id)).size;
  const before=[['job1',30,true,true],['job2',40,true,true],['job3',50,true,true]];
  const after=[['job1',12,true,true],['job2',20,true,true],['job2',22,true,true],
    ['job3',30,false,true],['job4',32,true,false]];
  assert.ok(after.length>before.length);
  assert.equal(count(before),3);
  assert.equal(count(after),2);
});
