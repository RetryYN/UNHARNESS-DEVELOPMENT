import test from "node:test";
import assert from "node:assert/strict";
import {project, mountPanel} from "./panel.mjs";

const key = {environmentId:"east", threadId:"same", projectId:"demo"};
const row = {environmentId:"east", id:"same", projectId:"demo", title:"sensitive",
  updatedAt:"2026-01-01T00:00:00Z", latestRun:{runId:"secret", status:"running"}};
const twin = {...row, environmentId:"west"};
function fixture(t) {
  const elements = {};
  const root = {querySelector: name => elements[name] ??= {hidden:true, scrollTop:0,
    toggleAttribute(_, flag) { this.open = flag; },
    showModal() { this.open = true; },
    close() { this.open = false; this.onclose?.(); }, focus() { root.activeElement = this; },
    querySelector: name => root.querySelector(name), replaceChildren() { this.innerHTML = ""; }}};
  const host = {append() {}, attachShadow: () => root, remove() { this.removed = true; }};
  globalThis.document = {createElement: () => host};
  t.after(() => delete globalThis.document);
  const panel = mountPanel(host, key);
  const content = elements["#content"];
  return {host, panel, content, elements, select: () => content.onclick({preventDefault() {},
    target:{closest: () => ({classList:{contains: () => true}})}})};
}
function clock(t) {
  t.mock.timers.enable({apis:["Date","setTimeout"], now:Date.parse(row.updatedAt)});
  const f = fixture(t);
  f.panel.update([row],true);
  return {...f, tick: ms => t.mock.timers.tick(ms), open: () => f.elements["#launch"].onclick()};
}
test("reopening before the queued close event starts at the list", t => {
  const {open,select,elements} = clock(t);
  open();
  select();
  assert.equal(elements.article.open,true);
  elements.dialog.open = false; // Escape closes immediately, close is queued.
  open();
  assert.equal(elements.article.open,false);
  select();
  elements.dialog.onclose();
  assert.equal(elements.article.open,true);
});
test("closed panel stays idle and reopening checks the observation again", t => {
  const {open,tick,elements,content} = clock(t);
  open();
  elements["nav button"].onclick();
  tick(60001);
  assert.doesNotMatch(content.innerHTML,/観測が古く/);
  open();
  assert.match(content.innerHTML,/観測が古く.*実行の停止を示すものではありません/);
});
test("age over 60 seconds warns without losing detail, link focus or scroll; update resets deadline", t => {
  const {open,tick,elements,content,select,panel} = clock(t);
  open();
  select();
  elements.dialog.scrollTop = 72;
  const link = content.querySelector("article a");
  link.focus();
  let restored = 0;
  link.focus = options => { if (options.preventScroll) restored++; };
  tick(60000);
  assert.doesNotMatch(content.innerHTML,/観測が古く/);
  tick(1);
  assert.match(content.innerHTML,/観測が古く/);
  assert.equal(restored,1);
  assert.equal(elements.article.open,true);
  assert.equal(elements.dialog.scrollTop,72);
  panel.update([{...row,updatedAt:new Date().toISOString()}],true);
  assert.doesNotMatch(content.innerHTML,/観測が古く/);
  tick(60001);
  assert.match(content.innerHTML,/観測が古く/);
});
test("a deadline cannot restore disconnected, missing or revoked content", t => {
  const {open,tick,content,panel,host} = clock(t);
  open();
  for (const live of [false,true]) {
    panel.update([],live);
    tick(60001);
    assert.equal(content.innerHTML,"");
    panel.update([{...row,updatedAt:new Date().toISOString()}],true);
  }
  panel.revoke();
  tick(60001);
  assert.ok(host.removed);
  assert.equal(content.innerHTML,"");
});
test("missing shell clears content and resumes same detail, explicit revocation is final", t => {
  const {panel, content, host, elements, select} = fixture(t);
  panel.update([row],true);
  select();
  panel.update([],true);
  assert.equal(content.innerHTML,"");
  panel.update([row],true);
  assert.match(content.innerHTML,/east/);
  assert.equal(elements.article.open,true);
  assert.ok(!host.removed);
  panel.revoke();
  panel.update([row],true);
  assert.equal(content.innerHTML,"");
  assert.ok(host.removed);
});
test("offline first render allows opening a message", t => {
  const {panel,elements} = fixture(t);
  panel.update([],false);
  assert.equal(elements["#launch"].hidden,false);
  assert.match(elements["#notice"].textContent,/接続/);
});
test("missing target with foreign rows resumes, but explicit loss stays closed", t => {
  const {panel,content,host,elements,select} = fixture(t);
  panel.update([row,twin],true);
  select();
  for (const other of [twin, {...row,id:"previous"}]) {
    panel.update([null,other],true);
    assert.equal(content.innerHTML,"");
    assert.ok(!host.removed);
    assert.match(elements["#notice"].textContent,/概要/);
    panel.update([twin,row],true);
    assert.match(content.innerHTML,/east/);
    assert.equal(elements.article.open,true);
  }
  panel.update([{...row,deletedAt:"now"},twin],true);
  panel.update([row],true);
  assert.ok(host.removed);
  assert.equal(content.innerHTML,"");
});
test("selection acknowledges changed run after disconnect", t => {
  const {panel,elements,select} = fixture(t);
  panel.update([row],true);
  panel.update([],false);
  panel.update([{...row,latestRun:{runId:"new"}}],true);
  assert.equal(elements["#notice"].hidden,false);
  select();
  assert.equal(elements["#notice"].hidden,true);
});
test("null shell is not a record", () => assert.ok(project(key,[null,row])));
test("unchanged update retains DOM and scroll", t => {
  const {panel,content,elements,select} = fixture(t);
  panel.update([row],true);
  select();
  elements.dialog.scrollTop = 80;
  Object.defineProperty(content,"innerHTML",{set() { assert.fail("replaced unchanged markup"); }});
  panel.update([{...row}],true);
  assert.equal(elements.dialog.scrollTop,80);
});
test("changed state restores focus to the same return link and keeps scroll", t => {
  const {panel,content,elements,select} = fixture(t);
  panel.update([row],true);
  select();
  elements.dialog.scrollTop = 81;
  const link = content.querySelector("article a");
  link.focus();
  let restored = false;
  link.focus = options => { restored = options.preventScroll; };
  panel.update([{...row,latestRun:{...row.latestRun,status:"completed"}}],true);
  assert.equal(restored,true);
  assert.equal(elements.dialog.scrollTop,81);
});
test("scope survives reordering and never falls back to another shell", () => {
  const a = project(key, [row, twin]);
  assert.equal(a.rows[0].key, project(key, [twin, row]).rows[0].key);
  assert.equal(a.rows[0].run, null);
  assert.equal(a.rows[0].state, "running");
  assert.doesNotMatch(JSON.stringify(a), /secret|sensitive|west/);
  for (const candidate of [twin, {...row, projectId:"other"}, {...row, archivedAt:"now"},
    {...row, deletedAt:"now"}, {...row, handoff:{}}]) {
    assert.equal(project(key, [candidate]), null);
  }
  assert.equal(project(key, [row,row]), null);
});
