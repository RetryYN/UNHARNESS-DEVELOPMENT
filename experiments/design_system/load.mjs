// Independent synthetic workloads. Browser observations are not a traffic forecast.
import {example,simulate} from "../../modules/insight/load.mjs";
import assert from "node:assert/strict";
for (const spread of [1,10,20]) {
  const events=example(spread);
  const {completed,refused,waiting,p95Wait,p95Job,endStock,writes,finished}=simulate(events);
  assert.equal(events.length,completed+refused+waiting);
  assert.equal(writes,finished+endStock);
  console.log({spread,requests:events.length,completed,refused,waiting,p95Wait,p95Job,endStock});
}
