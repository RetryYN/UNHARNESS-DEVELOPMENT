// Offline projections. Test identities, contract history and manifests are synthetic.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { checkMembership } from '../../unharness/membership.ts';
import { checkContractUpdate } from '../../unharness/contract.ts';
import { assessReview, reviewRevision } from '../../unharness/review.ts';

const digest = text => createHash('sha256').update(text).digest('hex');
const sha = text => digest(text).slice(0, 40);
const repo = name => ({name, base: sha(name + 'main'), head: sha(name + 'head'),
  mergeTree: sha(name + 'tree')});
const provider = repo('sample/common'), site = repo('sample/site'), cms = repo('sample/cms');
const target = (requestId, repositories, contracts = []) => ({
  tenantId: 'demo', projectId: 'local', contractId: 'isolated', operation: 'check', requestId,
  repositories, contracts, requiredChecks: ['local'],
  ...Object.fromEntries(['inputDigest','policyDigest','packDigest','scopeDigest','allowedDiffDigest']
    .map(key => [key, digest('trial:' + key)]))
});

test('AT-08/13: eight synthetic merge trees, no inferred check or independent review', () => {
  const rows = JSON.parse(readFileSync(new URL('./prs.json', import.meta.url), 'utf8'));
  assert.equal(rows.length, 8);
  assert.equal(new Set(rows.map(r => r.merge)).size, 8);
  assert.equal(new Set(rows.map(r => r.pr)).size, 8);
  for (const row of rows) {
    assert.equal(row.parents[1], row.head);
    assert.notEqual(row.parents[0], row.base);
    assert.notEqual(row.merge, row.tree);
    const make = base => target('trial-' + row.pr, [{name: 'example/project', base,
      head: row.head, mergeTree: row.tree}]);
    // Keep the observed tree fixed to vary only base. No assertion about what ship checked.
    const current = make(row.parents[0]);
    const run = {runId:'test-' + row.pr, workerId:'fixture', controlEpoch:1,
      assignmentEpoch:1, revision:reviewRevision(current)};
    assert.equal(assessReview({current,run:{...run,revision:reviewRevision(make(row.base))}})
      .reason, 'target-changed');
    assert.equal(assessReview({current, run}).reason, 'machine-not-current');
    const machine = {...run,state:'completed',checks:[{name:'local',result:'pass',evidenceId:'fake'}]};
    assert.equal(assessReview({current, run, machine}).reason, 'independent-evidence-missing');
  }
});

function declarations(product, members) {
  const home = members[0].name;
  return members.map(({name}) => ({repository:name,
    project:{schema_version:'unharness.project/v1',repository_identity:name},
    product:{schema_version:'unharness.product/v1',product_name:product, home,
      members:name === home ? members.map(r => r.name) : [], contracts:{}, pins:{}}}));
}

test('AT-04: project each product separately, never add other-product permissions', () => {
  const a = declarations('site', [site, provider]);
  const b = declarations('cms', [cms, provider]);
  for (const rows of [a,b]) assert.equal(checkMembership(rows[0].repository, rows).ok, true);
  const joint = declarations('site', [site, provider, cms]);
  assert.equal(checkMembership(site.name, joint).ok, true);
  joint[2].product.product_name = 'cms';
  assert.equal(checkMembership(site.name, joint).reason, 'product-mismatch');
  assert.equal(checkMembership(site.name, [...a,a[0]]).reason, 'duplicate-repository');
  assert.equal(checkMembership(site.name, [a[0],b[1]]).reason, 'home-mismatch');
});

test('AT-05: product roots share one repository, physical overlap is checked across worktrees', () => {
  // Fixture uses pre-resolved repository-relative roots. No file-system containment claim.
  const hold = (a,b) => a.repoId === b.repoId && [a,b].some((x,i) => {
    const y = i ? a : b;
    return x.root === y.root || x.root === '.' || y.root.startsWith(x.root + '/');
  });
  const a = {product:'cms',repoId:1,root:'packages/cms',worktree:'one'};
  const b = {product:'portal',repoId:1,root:'packages/cms2',worktree:'two'};
  assert.equal(hold(a,b), false);
  assert.equal(hold(a,{...b,root:'packages'}), true);
  assert.equal(hold(a,{...b,root:a.root}), true);
  assert.equal(hold(a,{...b,repoId:2,root:a.root}), false);
});

const pin = version => ({owner:provider.name,path:'shared/schema.json',digest:digest(version)});
const old = sha('prior');
const history = {owner:provider.name, path:pin('v1').path, ref:'refs/heads/main', tip:provider.base,
  read(id) {
    if (![old, provider.base].includes(id)) return;
    const bytes = Buffer.from(id === old ? 'v1' : 'v2');
    return {sha:id,parents:id === old ? [] : [old],file:{size:bytes.length,bytes}};
  }};
function link(user,version) {
  const current = target('update', [provider,user], [pin(version)]);
  return {current,revision:reviewRevision(current),consumer:user.name,
    consumerTree:user.mergeTree,main:provider.base,pin:pin(version)};
}

test('AT-06: two consumers can migrate at different times by splitting the existing review input', () => {
  const combined = target('update',[provider,site,cms],[pin('v1'),pin('v2')]);
  assert.throws(() => reviewRevision(combined), /invalid review target/);
  const a = link(site,'v1'), b = link(cms,'v2');
  assert.equal(checkContractUpdate(a,history).reason, 'historical');
  assert.equal(checkContractUpdate(b,history).reason, 'current');
  assert.equal(checkContractUpdate({...a,consumer:b.consumer,consumerTree:b.consumerTree},
    history).decision, 'hold');
  assert.equal(checkContractUpdate(link(cms,'v3'),history).decision, 'hold');
  assert.equal(checkContractUpdate(a,history).decision, 'continue');
  assert.equal(checkContractUpdate({...a,current:b.current},history).decision, 'hold');
});

test('AT-06: same repository, tree and pin cannot distinguish products without a scoped input', () => {
  const blog = {...site,repoId:1,product:'blog',root:'products/blog'};
  const portal = {...blog,product:'portal',root:'products/portal'};
  // Control: these extra fields are outside the type read by review.ts.
  const unscoped = link(blog,'v1'), other = link(portal,'v1');
  assert.equal(unscoped.revision, other.revision);
  assert.equal(checkContractUpdate({...other,revision:unscoped.revision},history).decision,'continue');

  // Trial adapter only. Rebuild scope from the destination at use time, never from the receipt.
  const scoped = (user,version) => {
    const update = link(user,version);
    const {owner,path,digest:bytes} = update.pin;
    update.current.scopeDigest = digest(JSON.stringify([user.product,user.repoId,user.root,
      update.consumerTree,owner,path,bytes]));
    return {...update,revision:reviewRevision(update.current)};
  };
  const accepted = scoped(blog,'v1').revision;
  function check(destination,version,support) {
    if (!destination?.product || !destination.repoId || !destination.root) return 'missing-scope';
    const fresh = scoped(destination,version);
    const result = checkContractUpdate({...fresh,revision:accepted},history);
    if (result.decision === 'hold') return result.reason;
    return support === 'supported' ? 'continue' : 'hold';
  }
  assert.equal(check(blog,'v1','supported'),'continue');
  for (const changed of [portal,{...blog,product:'portal'},{...blog,root:portal.root},
                         {...blog,repoId:2},{...blog,mergeTree:sha('other')}])
    assert.equal(check(changed,'v1','supported'),'target-changed');
  assert.equal(check(blog,'v2','supported'),'target-changed');
  assert.equal(check({...blog,root:undefined},'v1','supported'),'missing-scope');
  for (const state of ['withdrawn','incompatible',undefined])
    assert.equal(check(blog,'v1',state),'hold');
});

// Synthetic mandatory checks and run. The adapter checks per-item provenance before grouping
// them into the existing machine report. No independent reviewer is simulated.
const plan = {...target('ci',[site]),requiredChecks:['tests/A','tests/B']};
const run = {runId:'ci-1',workerId:'fixture',controlEpoch:1,assignmentEpoch:1,
  revision:reviewRevision(plan)};
const source = {runId:run.runId,revision:run.revision,environment:'linux',shard:1,attempt:2};
const [a,b] = plan.requiredChecks.map(name => ({...source,name,result:'pass',evidenceId:'receipt-'+name}));
function compare(checks) {
  if (checks.some(c => Object.keys(source).some(key => c[key] !== source[key])))
    return 'foreign-evidence';
  return assessReview({current:plan,run,machine:{...run,state:'completed',checks}}).reason;
}

test('AT-13: a green status and a nonempty count do not replace the planned CI inventory', () => {
  assert.throws(() => reviewRevision({...plan,requiredChecks:[]}), /invalid review target/);
  assert.equal(compare([]),'missing-checks');
  assert.equal(compare([a]),'missing-checks');
  assert.equal(compare([a,a]),'invalid-check');
  assert.equal(compare([a,{...b,name:'tests/C'}]),'invalid-check');
  assert.equal(compare([b,a]),'independent-evidence-missing');
});

test('AT-13: matching names cannot hide skipped, failed or unrelated checks', () => {
  assert.equal(compare([a,{...b,result:'skipped'}]),'invalid-check');
  assert.equal(compare([a,{...b,result:'fail'}]),'defect');
  assert.equal(compare([a,{...b,evidenceId:''}]),'invalid-check');
  for (const other of [{runId:'ci-2'},{environment:'mac'},{shard:2},{attempt:1}])
    assert.equal(compare([a,{...b,...other}]),'foreign-evidence');
  const previous = reviewRevision({...plan,repositories:[{...site,base:sha('previous')}]});
  assert.equal(compare([a,{...b,revision:previous}]),'foreign-evidence');
});
