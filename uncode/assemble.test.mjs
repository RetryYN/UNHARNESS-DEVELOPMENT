import test from "node:test";
import assert from "node:assert/strict";
import {execFileSync,spawnSync} from "node:child_process";
import {mkdtempSync,mkdirSync,writeFileSync,readFileSync,cpSync,symlinkSync,rmSync,existsSync} from "node:fs";
import {join} from "node:path";
import {tmpdir} from "node:os";

const pin = readFileSync(new URL("assemble.mjs",import.meta.url),"utf8").match(/"([a-f0-9]{40})"/)[1];
test("instructions use a fresh destination and the same upstream version as the script", () => {
  const text = readFileSync(new URL("README.md",import.meta.url),"utf8");
  assert.match(text,/\[guid\]::NewGuid\(\)/);
  const links = [...text.matchAll(/t3code\/blob\/([a-f0-9]{40})\//g)];
  assert.ok(links.length);
  assert.ok(links.every(link => link[1] === pin));
});
// Neither the caller's Git identity nor its repository may reach the fixture.
const clean = Object.fromEntries(Object.entries(process.env).filter(([name]) => !/^GIT_/i.test(name)));
for (const kind of ["clean","dirty","existing","link","nested"]) test("assembly: "+kind, t => {
  const temp = mkdtempSync(join(tmpdir(),"uncode-"));
  t.after(() => rmSync(temp,{recursive:true,force:true}));
  const env = {...clean,GIT_CONFIG_GLOBAL:join(temp,"no-config"),GIT_CONFIG_NOSYSTEM:"1"};
  const repo = join(temp,"repo"), base = join(repo,"apps/web/src/components");
  const route = join(base,"ThreadRouteView.tsx"), dest = join(base,"uncode");
  mkdirSync(base,{recursive:true});
  const git = (...args) => execFileSync("git",["-C",repo,...args],{encoding:"utf8",env}).trim();
  git("init","-q");
  writeFileSync(route,"{background ? null : redirect}\n");
  writeFileSync(join(repo,".gitignore"),"uncode/\n");
  git("add",".");
  git("-c","user.name=Fixture","-c","user.email=","commit","-qm","fixture");
  // Substitute only the source pin in this temporary copy.
  for (const file of ["Uncode.jsx","board.mjs","panel.mjs","subscription.mjs"])
    cpSync(new URL(file,import.meta.url),join(temp,file));
  const script = join(temp,"assemble.mjs");
  writeFileSync(script,readFileSync(new URL("assemble.mjs",import.meta.url),"utf8")
    .replace(pin,git("rev-parse","HEAD")));
  if (kind==="dirty") writeFileSync(join(repo,"local"),"keep");
  if (kind==="existing") mkdirSync(dest);
  if (kind==="link") symlinkSync(temp,dest,"junction");
  if (kind==="nested") cpSync(join(repo,"apps"),join(repo,"nested/apps"),{recursive:true});
  const input = kind==="nested" ? join(repo,"nested") : repo;
  const result = spawnSync(process.execPath,[script,input,"east","p","t"],{encoding:"utf8",env});
  if (kind==="clean") {
    assert.equal(result.status,0,result.stderr);
    assert.ok(existsSync(join(dest,"target.json")));
    assert.ok(existsSync(join(dest,"subscription.mjs")));
    assert.ok(!existsSync(join(dest,"receipt.mjs")));
  } else {
    assert.notEqual(result.status,0);
    assert.equal(readFileSync(join(input,"apps/web/src/components/ThreadRouteView.tsx"),"utf8"),
      "{background ? null : redirect}\n");
    assert.ok(!existsSync(join(input,"apps/web/src/components/uncode/target.json")));
  }
});
