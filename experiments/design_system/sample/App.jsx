/**
 * Fictional garden calendar with three deliberate defects for the browser trial:
 * keyboard focus is lost on month change, some text has low contrast, and an
 * empty daily list crashes the screen. Do not copy these defects into a product.
 */
import React, { useEffect, useState } from "react";
import { Badge, Button, Card, CardContent, CardHeader } from "./ui.jsx";

const LABELS = { waiting: ["確認待ち", "warn"], booked: ["予約済み", "good"] };
const fromHash = () => location.hash.match(/^#calendar-(\d{4}-\d{2})$/)?.[1] ?? "2026-12";
export function shift(month, step) {
  const [year, value] = month.split("-").map(Number);
  return new Date(Date.UTC(year, value - 1 + step, 1)).toISOString().slice(0, 7);
}
export function days(month) {
  const [year, value] = month.split("-").map(Number);
  const offset = new Date(Date.UTC(year, value - 1, 1)).getUTCDay();
  return Array.from({ length: 42 }, (_, i) =>
    new Date(Date.UTC(year, value - 1, i + 1 - offset)).toISOString().slice(0, 10));
}
function Month({ month, visits }) {
  const go = step => { location.hash = "calendar-" + shift(month, step); };
  const [year, value] = month.split("-").map(Number);
  return <Card>
    <CardHeader className="bar">
      <Button aria-label="前の月" onClick={() => go(-1)}>←</Button>
      <Button aria-label="次の月" onClick={() => go(1)}>→</Button>
      <h2>{`${year} 年 ${value} 月`}</h2>
    </CardHeader>
    <CardContent className="calendar">
      {days(month).map(day => <div key={day} className={day.startsWith(month) ? "day" : "day outside"}>
        <time dateTime={day}>{Number(day.slice(8))}</time>
        {visits.filter(v => v.at.startsWith(day)).map(v => <div key={v.id} className="visit">
          <Badge variant={LABELS[v.status]?.[1] ?? "neutral"}>{LABELS[v.status]?.[0] ?? v.status}</Badge>
          <p>{v.title}</p>
        </div>)}
      </div>)}
    </CardContent>
  </Card>;
}
export function App() {
  const [month, setMonth] = useState(fromHash);
  const [input, setInput] = useState(null);
  useEffect(() => {
    const update = () => setMonth(fromHash());
    addEventListener("hashchange", update);
    let active = true;
    Promise.all(["/app/data.json", "/api/schedule"].map(url => fetch(url).then(r => r.json())))
      .then(([data, plan]) => { if (active) setInput({ daily: data.daily, visits: plan.schedule }); });
    return () => { active = false; removeEventListener("hashchange", update); };
  }, []);
  if (!input) return <p role="status">読込み中</p>;
  // Defect: an empty list has no first item.
  const latest = input.daily[0].date.slice(5);
  return <main>
    <h1>架空植物園の見学予定</h1>
    <Card>
      <CardHeader><h2>来園の記録</h2></CardHeader>
      <CardContent><p>最新の合成記録 {latest}</p><Badge variant="warn">試験用の表示です</Badge></CardContent>
    </Card>
    {/* Defect: the changing key recreates the focused button. */}
    <Month key={month} month={month} visits={input.visits} />
  </main>;
}
