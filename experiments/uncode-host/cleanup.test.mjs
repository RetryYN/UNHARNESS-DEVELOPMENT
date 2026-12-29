import test from "node:test";
import assert from "node:assert/strict";
import {cleanup} from "./cleanup.mjs";

for (const code of [0,1,2]) for (const failures of [[],["browser"],["server"],["browser","server"]]) {
  test(`cleanup after exit ${code}: ${failures.join("+") || "success"}`, async () => {
    const calls = [], reports = [], status = {exitCode:code};
    const close = name => {
      calls.push(name);
      if (failures.includes(name)) throw Error("private fixture detail");
    };
    await cleanup({close:async () => close("browser")}, () => close("server"),
      status, (...args) => reports.push(args));
    assert.deepEqual(calls, ["browser","server"]);
    assert.equal(status.exitCode, code || (failures.length ? 2 : 0));
    assert.deepEqual(reports, failures.length ? [["cleanup failed",...failures]] : []);
  });
}
