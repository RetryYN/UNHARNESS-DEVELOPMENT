import {test} from "node:test";
import assert from "node:assert/strict";
import {spawn, spawnSync} from "node:child_process";
import {once} from "node:events";
import {mkdtempSync, readFileSync, readdirSync, renameSync, rmSync, statSync, writeFileSync} from "node:fs";
import {request} from "node:http";
import {connect} from "node:net";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {fileURLToPath} from "node:url";
import {createBoardServer} from "./serve.mjs";

const SCRIPT = fileURLToPath(new URL("./serve.mjs", import.meta.url));
const SAMPLE = readFileSync(new URL("./sample.json", import.meta.url), "utf8");
const START = Date.parse(JSON.parse(SAMPLE).now);
const OLD = "観測が古く、現在の状態は未確認", FAILED = "一覧を取得できませんでした";
const sample = patch => ({...JSON.parse(SAMPLE), ...patch});
const count = (html, word) => html.split(word).length - 1;
const row = (html, title) => html.split(`<strong>${title}</strong>`)[1].split("</li>")[0];

function folder(t) {
  const dir = mkdtempSync(join(tmpdir(), "uncode-serve-"));
  t.after(() => rmSync(dir, {recursive: true, force: true}));
  return dir;
}
function ask(port, {method = "GET", path = "/", headers = {}} = {}) {
  return new Promise((resolve, reject) => {
    request({host: "127.0.0.1", port, method, path, headers, agent: false}, res => {
      let body = "";
      res.setEncoding("utf8").on("data", d => body += d).on("end", () => resolve({status: res.statusCode, headers: res.headers, body}));
    }).on("error", reject).end();
  });
}
// The clock stands still at the sample's own time unless a test moves it.
async function start(t, content = SAMPLE, wait) {
  const dir = folder(t), file = join(dir, "private-name.json"), logs = [];
  const at = {dir, file, logs, time: START};
  at.put = value => {
    const next = `${file}.next`;
    writeFileSync(next, typeof value === "string" || Buffer.isBuffer(value) ? value : JSON.stringify(value));
    renameSync(next, file);
  };
  if (content !== null) at.put(content);
  const {server, listen} = createBoardServer(file, {clock: () => new Date(at.time), wait, log: m => logs.push(m)});
  listen(0);
  await once(server, "listening");
  t.after(() => server.close());
  at.server = server;
  at.port = server.address().port;
  at.ask = options => ask(at.port, options);
  return at;
}

test("A reload shows the replaced input without a restart", async t => {
  const s = await start(t), first = await s.ask();
  assert.equal(first.status, 200);
  assert.match(first.headers["content-type"], /^text\/html; charset=utf-8$/);
  assert.match(first.body, /4件　回答待ち 1件/);
  const next = sample();
  next.sessions = [{...next.sessions[0], title: "差し替え後の作業"}];
  s.put(next);
  const second = await s.ask();
  assert.match(second.body, /差し替え後の作業/);
  assert.match(second.body, /1件　回答待ち 0件/);
  assert.doesNotMatch(second.body, /並行更新の中断試験/);
  assert.deepEqual(s.logs, []);
});

test("An input that is not updated becomes old at the time of the reload", async t => {
  const s = await start(t), title = "必須依存の欠落を検出";
  const observed = Date.parse(sample().sessions[0].observed_at);
  s.time = observed + 900_000;
  assert.ok(!row((await s.ask()).body, title).includes(OLD));
  s.time = observed + 900_001;
  assert.ok(row((await s.ask()).body, title).includes(OLD));
  s.time = START + 86_400_000;
  const {status, body} = await s.ask();
  assert.equal(status, 200);
  for (const {title} of sample().sessions) assert.ok(row(body, title).includes(OLD), title);
  // The observation time itself is not moved.
  assert.ok(body.includes('datetime="2026-12-27T23:59:40Z"'));
});

test("An old empty list does not look current", async t => {
  const s = await start(t, sample({sessions: []}));
  s.time = START + 900_000;
  const fresh = (await s.ask()).body;
  assert.match(fresh, /0件/);
  assert.match(fresh, /入力の作成 2026/);
  assert.equal(count(fresh, OLD), 0);
  s.time = START + 900_001;
  assert.equal(count((await s.ask()).body, OLD), 1);
});

test("An unusable input is neither empty nor the previous list, and recovers", async t => {
  const s = await start(t), secret = "SECRET-VALUE";
  const named = patch => sample({sessions: [{...sample().sessions[0], environment: secret, ...patch}]});
  const cases = {
    missing: null,
    empty: "",
    cut: JSON.stringify(named()).slice(0, -20),
    "broken UTF-8": Buffer.from(JSON.stringify(named({title: "é"})), "latin1"),
    "not an object": "null",
    "foreign contract": {...named(), contract: secret},
    "bad row": named({origin: `javascript:${secret}`}),
    "no input time": {...named(), now: undefined},
    "observed after the input": named({observed_at: "2026-12-28T00:00:01Z"}),
  };
  for (const [name, content] of Object.entries(cases)) {
    s.time = START + 60_000;
    s.put(SAMPLE);
    assert.match((await s.ask()).body, /4件/, name);
    if (content === null) rmSync(s.file);
    else s.put(content);
    s.logs.length = 0;
    const {status, headers, body} = await s.ask();
    assert.equal(status, 503, name);
    assert.equal(headers["cache-control"], "no-store", name);
    assert.ok(body.includes(FAILED), name);
    assert.doesNotMatch(body, /\d件|表示できる作業はありません|必須依存の欠落/, name);
    assert.equal(s.logs.length, 1, name);
    for (const hidden of [secret, "private-name", s.dir, "uncode-serve-"])
      assert.ok(!(body + s.logs).includes(hidden), `${name}: ${hidden}`);
    s.put(SAMPLE);
    const back = await s.ask();
    assert.equal(back.status, 200, name);
    assert.match(back.body, /4件/, name);
  }
});

test("The size limit counts bytes, and an input over it shows no list", async t => {
  const s = await start(t), limit = 4 * 1024 * 1024;
  const sized = size => Buffer.concat([Buffer.from(SAMPLE), Buffer.alloc(size - Buffer.byteLength(SAMPLE), " ")]);
  s.put(sized(limit));
  assert.equal((await s.ask()).status, 200);
  const title = "長".repeat(limit / 3);
  for (const content of [sized(limit + 1), sample({sessions: [{...sample().sessions[0], title}]})]) {
    s.logs.length = 0;
    s.put(content);
    const {status, body} = await s.ask();
    assert.equal(status, 503);
    assert.ok(body.includes(FAILED) && body.length < 20_000);
    assert.deepEqual(s.logs, ["一覧を取得できませんでした: ファイルが大きすぎます"]);
  }
  s.put(SAMPLE);
  assert.equal((await s.ask()).status, 200);
});

test("A clock behind the input is reported, not rounded", async t => {
  const s = await start(t, sample({sessions: []}));
  s.time = START - 1;
  assert.ok((await s.ask()).body.includes(FAILED));
  s.put(SAMPLE);
  assert.equal((await s.ask()).status, 503);
  s.time = START;
  assert.equal((await s.ask()).status, 200);
});

test("An input with a BOM opens the same list", async t => {
  const s = await start(t), plain = await s.ask();
  s.put(`\uFEFF${SAMPLE}`);
  const {status, body} = await s.ask();
  assert.equal(status, 200);
  assert.equal(body, plain.body);
});

test("Only loopback, the exact Host and read methods reach the list", async t => {
  const s = await start(t), own = `127.0.0.1:${s.port}`;
  assert.equal(s.server.address().address, "127.0.0.1");
  const refused = async (options, status) => {
    const r = await s.ask(options);
    assert.equal(r.status, status, JSON.stringify(options));
    assert.equal(r.headers["cache-control"], "no-store");
    assert.equal(r.body, "");
    return r;
  };
  for (const host of ["example.invalid", `example.invalid:${s.port}`, `localhost:${s.port}`, "127.0.0.1",
    `127.0.0.1:${s.port + 1}`, `${own}.example.invalid`]) await refused({headers: {Host: host}}, 403);
  for (const method of ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"])
    assert.equal((await refused({method}, 405)).headers.allow, "GET, HEAD");
  for (const path of ["/favicon.ico", "/private-name.json", "/../private-name.json", "http://example.invalid/"])
    await refused({path}, 404);
  const head = await s.ask({method: "HEAD"});
  assert.deepEqual([head.status, head.headers["cache-control"], head.body], [200, "no-store", ""]);
  const get = await s.ask({headers: {Host: own}});
  assert.deepEqual([get.status, get.headers["cache-control"]], [200, "no-store"]);

  const raw = async text => {
    const socket = connect(s.port, "127.0.0.1");
    let reply = "";
    socket.setEncoding("utf8").on("data", d => reply += d).on("error", () => {});
    socket.write(text);
    await once(socket, "close");
    return reply;
  };
  const close = "Connection: close\r\n\r\n";
  for (const [text, status] of [[`GET / HTTP/1.1\r\n${close}`, 403],
    [`GET / HTTP/1.1\r\nHost: ${own}\r\nHost: example.invalid\r\n${close}`, 403],
    [`GET / HTTP/1.1\r\nHost: example.invalid\r\nHost: ${own}\r\n${close}`, 403],
    [`GET / HTTP/1.1\r\nHost: ${own}\r\nHost: ${own}\r\n${close}`, 403],
    [`GET / HTTP/1.1\r\nHost: example.invalid\r\nExpect: other\r\n${close}`, 403],
    [`GET / HTTP/1.1\r\nHost: ${own}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n`, 400],
    [`POST / HTTP/1.1\r\nHost: ${own}\r\nExpect: 100-continue\r\nContent-Length: 4\r\n\r\n`, 405],
    [`GET / HTTP/1.1\r\nHost: example.invalid\r\nExpect: 100-continue\r\n\r\n`, 403],
    [`GET / HTTP/9.9\r\nHost: ${own}\r\n${close}`, 400], ["not a request\r\n\r\n", 400],
    [`GET /${"x".repeat(20000)} HTTP/1.1\r\nHost: ${own}\r\n${close}`, 400]]) {
    const reply = await raw(text), name = text.slice(0, 60);
    assert.match(reply, new RegExp(`^HTTP/1\\.1 ${status} [^]*Cache-Control: no-store\r\n`), name);
    assert.ok(reply.endsWith("\r\n\r\n"), name);
  }
  const unread = await raw(`POST / HTTP/1.1\r\nHost: ${own}\r\nExpect: 100-continue\r\nContent-Length: 4\r\n\r\n`);
  assert.match(unread, /\r\nConnection: close\r\n/, "the missing body must not be taken for the next request");
  for (const expected of ["other", "100-continue"])
    assert.match(await raw(`GET / HTTP/1.1\r\nHost: ${own}\r\nExpect: ${expected}\r\n${close}`), /^HTTP\/1\.1 200 [^]*Cache-Control: no-store/);
  assert.equal((await s.ask()).status, 200, "a broken request does not stop the server");
});

test("Repeated views change no file and create none", async t => {
  const s = await start(t), before = statSync(s.file, {bigint: true});
  for (let i = 0; i < 20; i++) assert.equal((await s.ask()).status, 200);
  s.put("{");
  for (let i = 0; i < 3; i++) assert.equal((await s.ask()).status, 503);
  assert.equal(readFileSync(s.file, "utf8"), "{");
  s.put(SAMPLE);
  const put = statSync(s.file, {bigint: true});
  for (let i = 0; i < 20; i++) await s.ask();
  const after = statSync(s.file, {bigint: true});
  assert.deepEqual([after.ino, after.size, after.mtimeNs], [put.ino, put.size, put.mtimeNs]);
  assert.equal(after.size, before.size);
  assert.equal(readFileSync(s.file, "utf8"), SAMPLE);
  assert.deepEqual(readdirSync(s.dir), ["private-name.json"]);
});

test("Only valid snapshots up to 5 ms ahead get one independent recheck", {timeout: 10000}, async t => {
  for (const ahead of [0, 1, 3, 4, 5, 6, 60_000]) {
    for (const valid of [true, false]) {
      for (const requests of [1, 3]) {
        const waits = [], release = [], input = sample();
        if (!valid) input.contract = "foreign";
        const s = await start(t, input, ms => new Promise(resolve => {
          waits.push(ms);
          release.push(resolve);
          if (waits.length === requests) {
            s.time = START;
            for (const done of release) done();
          }
        }));
        s.time = START - ahead;
        const replies = await Promise.all(Array.from({length: requests}, () => s.ask()));
        const retry = valid && ahead > 0 && ahead <= 5;
        assert.deepEqual(waits, retry ? Array(requests).fill(16) : []);
        for (const reply of replies) {
          assert.equal(reply.status, valid && ahead <= 5 ? 200 : 503);
          if (valid && ahead > 5) assert.match(reply.body, /時計を確認して再読込み/);
        }
      }
    }
  }
});

test("A replacement during the recheck is validated again", async t => {
  let waits = 0;
  const s = await start(t, SAMPLE, () => {
    waits++;
    s.time = START;
    s.put("broken");
  });
  s.time = START - 3;
  const result = await s.ask();
  assert.equal(waits, 1);
  assert.equal(result.status, 503);
  assert.ok(!result.body.includes(sample().sessions[0].title));
});

test("A snapshot one millisecond ahead is refused until the clock catches up", async t => {
  const now = new Date(START).toISOString(), input = sample({now});
  input.sessions = [{...input.sessions[0], observed_at: now}];
  const waits = [];
  const s = await start(t, SAMPLE, ms => waits.push(ms));
  assert.match((await s.ask()).body, /4?/);
  s.put(input);
  s.time = START - 1;
  const refused = await s.ask();
  assert.equal(refused.status, 503);
  assert.ok(refused.body.includes(FAILED));
  assert.match(refused.body, /時計を確認して再読込み/);
  assert.ok(!refused.body.includes(input.sessions[0].title));
  assert.doesNotMatch(refused.body, /<script|http-equiv=["']?refresh/i);
  assert.equal(refused.headers.refresh, undefined);
  assert.equal((await s.ask()).status, 503);
  assert.deepEqual(waits, [16, 16]);
  s.time = START;
  const fresh = await s.ask();
  assert.equal(fresh.status, 200);
  assert.ok(fresh.body.includes(input.sessions[0].title));
  assert.equal(count(fresh.body, OLD), 0);
});

test("The command serves with the real clock and keeps the path out of its output", async t => {
  const dir = folder(t), file = join(dir, "private-name.json");
  const child = spawn(process.execPath, [SCRIPT, "--port", "0", file], {cwd: dir, stdio: ["ignore", "pipe", "pipe"]});
  let out = "", err = "";
  child.stderr.setEncoding("utf8").on("data", d => err += d);
  child.stdout.setEncoding("utf8");
  const closed = once(child, "close");
  try {
    while (!out.includes("\n")) out += (await once(child.stdout, "data"))[0];
    const port = Number(out.match(/^http:\/\/127\.0\.0\.1:(\d+)\/\n$/)[1]);
    assert.ok((await ask(port)).body.includes(FAILED));
    // The parent and the server can disagree by milliseconds. Only use old input here.
    writeFileSync(file, SAMPLE.replaceAll("2026-", "2020-"));
    // Four rows, their four details and the input itself.
    const stale = await ask(port);
    assert.equal(stale.status, 200);
    assert.equal(count(stale.body, OLD), 9);
    const busy = spawnSync(process.execPath, [SCRIPT, "--port", String(port), file], {encoding: "utf8", timeout: 20_000});
    assert.equal(busy.status, 1);
    assert.match(busy.stderr, /^待受けを開始できませんでした[^\n]*\n$/);
  } finally {
    child.kill();
    await closed;
  }
  assert.equal(err, "一覧を取得できませんでした: ファイルを読めません\n");
  assert.deepEqual(readdirSync(dir), ["private-name.json"]);
});

test("Help explains the use, and wrong arguments do not start a server", () => {
  const run = (...args) => spawnSync(process.execPath, [SCRIPT, ...args], {encoding: "utf8", timeout: 20_000});
  const help = run("--help");
  assert.deepEqual([help.status, help.stderr], [0, ""]);
  for (const word of ["snapshot.json", "--port", "41787", "Ctrl+C"]) assert.ok(help.stdout.includes(word), word);
  for (const args of [[], [""], ["a.json", "b.json"], ["--port", "65536", "a.json"], ["--port", "x", "a.json"],
    ["--private-name", "a.json"]]) {
    const r = run(...args);
    assert.deepEqual([r.status, r.stdout, r.stderr], [2, "", "usage: node uncode/serve.mjs [--port N] snapshot.json\n"]);
  }
});
