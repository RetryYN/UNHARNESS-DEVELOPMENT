// Synthetic fixture, loopback only. No desktop bridge, RPC, disk state or user profile.
import {createServer} from "node:http";
import {readFileSync} from "node:fs";

const page = `<!doctype html><html lang="ja"><meta charset="utf-8"><title>UNCODE · 隔離試験</title>
<style>body{font:16px system-ui;margin:10vh auto;max-width:48rem;padding:1rem;color:#203044;background:#f1f4f7}
textarea{width:90%;padding:1rem;font:inherit}kbd{background:white;padding:.3em}</style>
<main><strong>UNCODE　隔離試験 ｜ 合成データ</strong><h1>元の作業画面（模擬）</h1>
<p>右下の UNCODE から一覧を開き、作業を選択してください。</p>
<textarea aria-label="未保存の編集">未保存のメモ</textarea>
<p>試験キー　<kbd>1</kbd> 切断　<kbd>2</kbd> 再接続　<kbd>3</kbd> 並べ替え　
<kbd>4</kbd> 実行切替　<kbd>5</kbd> 失効　<kbd>6</kbd> 停止要求　<kbd>7</kbd> 終了確認　
<kbd>8</kbd> 次の返信で応答消失　<kbd>9</kbd> 質問更新</p>
<p id="count">合成の受理件数 0</p></main>
<script type="module">
import {mountPanel} from "./panel.mjs";
import {createReplies} from "./reply.mjs";
const row = {environmentId:"east", id:"work-01", projectId:"demo", title:"sample",
  latestRun:{runId:"one", status:"running"}, updatedAt:new Date().toISOString()};
const rows = [row, {...row,environmentId:"west",latestRun:{runId:"two",status:"failed"}}];
const target = {environmentId:"east",threadId:"work-01",projectId:"demo"};
const grant = {...target,contract:"demo",runId:"one",actor:"owner",owner:"owner",device:"demo",
  generation:1,authorized:true,expiresAt:Date.now()+3600000,kind:"user_input",open:true,
  requestId:"req-1",questionId:"color",version:"1",text:"合成試験です。好きな色を入力してください。"};
const receipts = new Map();
let loseNext = false, unavailable = false, proof;
const replies = createReplies({
  current:() => grant,
  respondToUserInput({environmentId,input:{commandId,threadId,requestId}}) {
    const receipt = {commandId,threadId,requestId,environmentId,accepted:true};
    receipts.set(commandId,receipt);
    document.querySelector("#count").textContent = "合成の受理件数 " + receipts.size;
    if (loseNext) {
      loseNext = false;
      unavailable = true;
      throw Error("synthetic lost response");
    }
    return receipt;
  },
  lookup(id) {
    if (unavailable) { unavailable = false; return null; }
    return receipts.get(id);
  },
});
const panel = mountPanel(document.body, target, {replies,stopFor:() => proof});
let live = true;
panel.update(rows,live);
document.addEventListener("keydown", e => {
  if (e.composedPath()[0].tagName === "TEXTAREA" || !/^[1-9]$/.test(e.key)) return;
  if (e.key === "1") live = false;
  if (e.key === "2") live = true;
  if (e.key === "3") rows.reverse();
  if (e.key === "4") row.latestRun = {runId:"next",status:"queued"};
  if (e.key === "5") { grant.authorized = false; panel.revoke(); }
  if (e.key === "6") {
    grant.open = false;
    row.source = {latestRunId:row.latestRun.runId,latestRunStopRequested:true};
  }
  if (e.key === "7" && row.source?.latestRunId === row.latestRun.runId)
    proof = {...target,runId:row.latestRun.runId,terminated:true,childrenTerminated:true,
      editsSaved:true,evidence:"synthetic"};
  if (e.key === "8") loseNext = true;
  if (e.key === "9") {
    grant.version = String(Number(grant.version)+1);
    grant.requestId = "req-" + grant.version;
  }
  panel.update(rows, live);
});
</script></html>`;
const assets = new Map(["board.mjs","panel.mjs","reply.mjs"].map(name => ["/"+name, readFileSync(new URL(name,import.meta.url))]));
createServer((req,res) => {
  res.setHeader("Cache-Control","no-store");
  if (req.method !== "GET" || (req.url !== "/" && !assets.has(req.url))) return res.writeHead(404).end();
  res.setHeader("Content-Type", (req.url === "/" ? "text/html" : "text/javascript")+"; charset=utf-8");
  res.end(req.url === "/" ? page : assets.get(req.url));
}).listen(41786,"127.0.0.1", () => console.log("http://127.0.0.1:41786/"));
