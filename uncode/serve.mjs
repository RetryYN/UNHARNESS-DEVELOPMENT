// Serves the read-only list from one snapshot file, on loopback only. Every request reads the file again.
import {setTimeout as delay} from "node:timers/promises";
import {createServer} from "node:http";
import {closeSync, openSync, readSync} from "node:fs";
import {parseArgs} from "node:util";
import {pathToFileURL} from "node:url";
import {readBoard, render} from "./view.mjs";

const HOST = "127.0.0.1", PORT = 41787, LIMIT = 4 * 1024 * 1024;
const USAGE = "usage: node uncode/serve.mjs [--port N] snapshot.json";
const HELP = `${USAGE}

作業一覧を手元のブラウザで見るための、読取り専用の待受けです。起動後に表示する URL を開きます。終了は Ctrl+C です。

  snapshot.json  一覧の入力（形式は uncode/sample.json と同じ。UTF-8、BOM 付きも可、4 MiB まで）
  --port N       待受けのポート（既定 ${PORT}、0 なら空きポート）
  --help         この説明を表示

- 再読込みのたびに入力を読み直します。入力を差し替えても再起動は不要です。
- 差し替えは、同じディレクトリに別名で書き終えてから名前を変更してください。
- 鮮度は表示した時点の時刻で計算します。stale_after_seconds を過ぎた観測は、現在の状態を未確認と表示します。
- 入力を読めない、大きすぎる、対象範囲外、入力の時刻が現在より新しい場合は「一覧を取得できませんでした」と表示します。
- 待受けは ${HOST} だけです。localhost など別の名前では開けません。この端末のほかの利用者やプログラムからは読めます。
- 入力の作成や更新は行いません。更新する処理は別に用意してください。`;

// Reads one byte past the limit at most, however large the file is or becomes.
function readLimited(path) {
  const buffer = Buffer.alloc(LIMIT + 1), fd = openSync(path, "r");
  try {
    let size = 0, n;
    while (size < buffer.length && (n = readSync(fd, buffer, size, buffer.length - size, null)) > 0) size += n;
    return buffer.subarray(0, size);
  } finally {
    closeSync(fd);
  }
}

// The reason is one of these fixed words. Error messages could carry input values or the user's path.
function load(path, now) {
  let reason = "ファイルを読めません";
  try {
    const bytes = readLimited(path);
    reason = "ファイルが大きすぎます";
    if (bytes.length > LIMIT) throw new Error("input over the limit");
    reason = "JSON として読めません";
    // Drops a leading BOM and rejects broken UTF-8 instead of replacing it.
    const snapshot = JSON.parse(new TextDecoder("utf-8", {fatal: true}).decode(bytes));
    reason = "形式、対象範囲または時刻が正しくありません";
    // Check the input against its own time first, so moving the time cannot hide a broken input.
    readBoard(snapshot);
    const age = now - Date.parse(snapshot.now);
    if (age < 0) {
      const reason = "入力の作成時刻が現在より先です。端末の時計を確認して再読込みしてください。";
      const html = render({now: now.toISOString(), rows: null});
      return {status: 503, reason, retry: age >= -5,
        html: html.replace("</header>", '<p class="wait">' + reason + '</p></header>')};
    }
    const html = render(readBoard({...snapshot, now: now.toISOString()}));
    // An empty list has no row that could show its age, so the page states the age of the input.
    const created = new Date(snapshot.now).toLocaleString("ja-JP", {timeZoneName: "short"});
    const old = age > snapshot.stale_after_seconds * 1000
      ? '<p class="wait">入力が更新されていません。観測が古く、現在の状態は未確認です。</p>' : "";
    return {status: 200, html: html.replace("</header>", `<p class="dim">入力の作成 ${created}</p>${old}</header>`)};
  } catch {
    return {status: 503, html: render({now: now.toISOString(), rows: null}), reason};
  }
}

export function createBoardServer(path, {clock = () => new Date(), log = console.error, wait = delay} = {}) {
  // A request without Host is refused below, so that the refusal also carries no-store.
  const answer = async (req, res) => {
    res.setHeader("Cache-Control", "no-store");
    // Another name that resolves to this address must not reach the list (DNS rebinding).
    // req.headers keeps only the first of several Host lines.
    const hosts = req.headersDistinct.host ?? [];
    if (hosts.length !== 1 || hosts[0] !== new URL(`http://${HOST}:${req.socket.localPort}`).host)
      return res.writeHead(403).end();
    if (req.method !== "GET" && req.method !== "HEAD") return res.writeHead(405, {Allow: "GET, HEAD"}).end();
    if (req.url !== "/") return res.writeHead(404).end();
    let result = load(path, clock());
    if (result.retry) {
      // One independent timer per request. Re-read the file: it may have been replaced.
      await wait(16);
      if (res.destroyed) return;
      result = load(path, clock());
    }
    const {status, html, reason} = result;
    if (reason) log(`一覧を取得できませんでした: ${reason}`);
    res.writeHead(status, {"Content-Type": "text/html; charset=utf-8"}).end(html);
  };
  const server = createServer({requireHostHeader: false}, answer);
  // Node.js answers these by itself otherwise, without no-store.
  server.on("checkExpectation", answer);
  // The final answer comes at once, without "100 Continue". Node.js then closes the connection itself.
  server.on("checkContinue", answer);
  const refuse = socket => {
    if (!socket.writable) return socket.destroy();
    socket.end("HTTP/1.1 400 Bad Request\r\nCache-Control: no-store\r\nConnection: close\r\nContent-Length: 0\r\n\r\n");
  };
  // No other protocol is offered. Without this listener Node.js would answer as if none was asked for.
  server.on("upgrade", (req, socket) => {
    socket.on("error", () => socket.destroy());
    refuse(socket);
  });
  server.on("clientError", (error, socket) => refuse(socket));
  return {server, listen: (port, ready) => server.listen(port, HOST, ready)};
}

function options(args) {
  try {
    const {values, positionals} = parseArgs({args, allowPositionals: true,
      options: {port: {type: "string", default: String(PORT)}, help: {type: "boolean"}}});
    if (values.help) return {help: true};
    if (positionals.length !== 1 || !positionals[0] || !/^\d{1,5}$/.test(values.port) || values.port > 65535) return null;
    return {path: positionals[0], port: Number(values.port)};
  } catch {
    return null;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const given = options(process.argv.slice(2));
  if (given?.help) console.log(HELP);
  else if (!given) {
    console.error(USAGE);
    process.exitCode = 2;
  } else {
    const {server, listen} = createBoardServer(given.path);
    server.on("error", () => {
      console.error("待受けを開始できませんでした。--port で別のポートを指定してください。");
      process.exitCode = 1;
    });
    listen(given.port, () => console.log(`http://${HOST}:${server.address().port}/`));
  }
}
