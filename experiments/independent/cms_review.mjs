// 実際に起動した試験の一覧を既存の査読判定へ渡す。対象・作成者・査読の記録は合成で、合流の証拠ではない。
//   標準入力: {"wanted":[],"actual":[],"swapped":[]}
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {createHash} from 'node:crypto'
import {reviewRevision, assessReview} from '../../unharness/review.ts'

const {wanted, actual, swapped} = JSON.parse(readFileSync(0, 'utf8'))
assert.ok(wanted.length && swapped.length === wanted.length)
const sha = text => createHash('sha256').update(text).digest('hex')
const head = 'a'.repeat(40)
const fixed = {product:'demo', repository:1, root:'.', dependency:'lock1', requiredNode:process.versions.node, checkout:'a'}

// bind=false は対象の範囲を判定に含めない比較用の弱い条件
function target(scope, bind) {
  const {product,repository,root,dependency,requiredNode} = scope
  return {tenantId:'trial',contractId:'local',projectId:'demo',requestId:'job',operation:'check',
    repositories:[{name:'example/demo',base:head,head,mergeTree:'b'.repeat(40)}],
    inputDigest:sha('input'),allowedDiffDigest:sha('none'),packDigest:sha('fixture'),policyDigest:sha('read'),
    contracts:[],requiredChecks:wanted,
    scopeDigest:sha(bind ? JSON.stringify([product,repository,root,dependency,requiredNode]) : 'read')}
}
function decision(changes={}, files=actual, bind=true, reviewed=true) {
  const run = {runId:'run',workerId:'worker',assignmentEpoch:1,controlEpoch:1,
               revision:reviewRevision(target(fixed,bind))}
  const machine = {...run,state:'completed',
                   checks:files.map((name,i)=>({name,result:'pass',evidenceId:'sentinel-'+i}))}
  const independent = {...run,evidenceId:'simulated-review',actorId:'other',family:'reader',
                       result:'pass',priorVerdictsHidden:true}
  const contributors = {...run,complete:true,writers:[{actorId:'maker',family:'writer'}]}
  return assessReview({current:target({...fixed,...changes},bind),run,machine,
                       independent:reviewed ? independent : undefined,contributors})
}
const changes = [{product:'site'}, {repository:2}, {root:'out/demo'}, {dependency:'lock2'}, {requiredNode:'other'}]
for (const change of changes) {
  assert.equal(decision(change,actual,false).verdict,'pass')
  assert.equal(decision(change).reason,'target-changed')
}
// 取り出し先のフォルダだけが違う場合は同じ対象として扱う
assert.equal(decision({checkout:'b'}).verdict,'pass')
assert.equal(decision({},swapped).reason,'invalid-check')
assert.equal(decision({},actual,true,false).reason,'independent-evidence-missing')
assert.equal(decision({},[]).reason,'missing-checks')
assert.equal(decision({},[...actual,actual[0]]).reason,'invalid-check')
console.log(JSON.stringify({stale_passes_unbound:changes.length,stale_passes_bound:0,
  same_count_swap:decision({},swapped).reason, review_missing:decision({},actual,true,false).reason}))
