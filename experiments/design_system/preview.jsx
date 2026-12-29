/** Isolated consumer of the sample components. No real contracts or commands. */
import React, { useState } from "react";
import { createRoot } from "react-dom/client";
import { Badge, Button, Card, CardContent, CardHeader, Tabs, TabsContent, TabsList, TabsTrigger } from "./sample/ui.jsx";
// replay.sh writes this file from prepare.py. It is not checked in.
import registry from "./registry.json";
import "./sample/style.css";

const definitions = {
  "session-status 版 1": ["回答待ち", "照合中", "停止確認中", "完了・不合格", "完了・合格"],
  "revision-diff 版 1": ["基準版", "対象版", "版違い", "競合"],
  "worker-choice 版 1": ["自動", "手動", "観測期限切れ", "候補なし"],
  "scope-confirm 版 1": ["対象", "変更内容", "許可不足", "取消", "確定", "再照合"],
};
// Fictional values from the fixture provider. No estimate or dispatch in the viewer.
const quota = { A: { official: 60, reserved: 12, protected: 20, available: 28 }, C: { official: 0, available: 0 } };
function Quota() {
  return <Tabs defaultValue="A">
    <TabsList aria-label="契約"><TabsTrigger value="A">契約 A</TabsTrigger>
      <TabsTrigger value="B">契約 B</TabsTrigger>
      <TabsTrigger value="C">契約 C</TabsTrigger></TabsList>
    <TabsContent value="A">
      <p>公式残量 {quota.A.official}　未反映の予約 {quota.A.reserved}　検査用の確保 {quota.A.protected}</p>
      <meter min="0" max="100" value={quota.A.available} aria-label="利用可能な目安" /> 目安 {quota.A.available}
    </TabsContent>
    <TabsContent value="B">
      <p role="status">未取得　公式の使用量を取得できるまで回復予定は不明です。</p>
    </TabsContent>
    <TabsContent value="C">
      <p>公式残量 {quota.C.official}　残量が回復するまでお待ちください。</p>
      <meter min="0" max="100" value={quota.C.available} aria-label="利用可能な目安" />
    </TabsContent>
  </Tabs>;
}
function Preview() {
  const [id, select] = useState("SC-001");
  const [index, change] = useState(0);
  const component = registry[id];
  const states = definitions[component];
  return <main>
    <h1>部品の確認</h1>
    <label>画面{" "}
      <select value={id} onChange={e => { select(e.target.value); change(0); }}>
        {Object.keys(registry).sort().map(key => <option key={key} value={key}>{key}</option>)}
      </select>
    </label>
    <Card data-component={component} data-run={component === "session-status 版 1" ? "sample-run" : undefined}>
      <CardHeader><h2>{component}</h2></CardHeader>
      <CardContent>{component === "usage-card 版 1" ? <Quota key={id} /> :
        <div className="states">
          <span role="status"><Badge>{states[index]}</Badge></span>
          <Button onClick={() => change((index + 1) % states.length)}>次の状態</Button>
        </div>}
      </CardContent>
    </Card>
  </main>;
}
createRoot(document.getElementById("root")).render(<Preview />);
