// 接続の切替え、宛先別の受信、査読依頼の重複に関する合成の候補。ファイル操作は呼出し側が差し替える。
import { existsSync, readdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from "node:fs";

type Marker = { session: string; epoch: number };
type Journal = { state: "planned" | "done" | "rolled_back"; previous: Marker | null; next: Marker };
const load = (path: string) => JSON.parse(readFileSync(path, "utf8"));
const save = (path: string, value: unknown) => writeFileSync(path, JSON.stringify(value));

export const current = (root: string): Marker | null => existsSync(`${root}/current`) ? load(`${root}/current`) : null;

/** 中断した切替えを戻してから、読んだ世代が変わっていない場合だけ次の世代へ進める。 */
export function activate(root: string, session: string, step: (name: string) => void = () => {}) {
  const journals = `${root}/journal`;
  let last = current(root)?.epoch ?? 0;
  for (const name of readdirSync(journals)) {
    const path = `${journals}/${name}`, entry: Journal = load(path);
    last = Math.max(last, entry.next.epoch);
    if (entry.state !== "planned") continue;
    const old = `${root}/previous-${entry.next.epoch}`;
    if (existsSync(old)) {
      // 別の登録が完了していれば、古い控えで上書きしない
      if (existsSync(`${root}/current`)) unlinkSync(old);
      else renameSync(old, `${root}/current`);
    }
    save(path, { ...entry, state: current(root)?.epoch === entry.next.epoch ? "done" : "rolled_back" });
  }
  const previous = current(root), next = { session, epoch: last + 1 };
  step("read");
  if (JSON.stringify(current(root)) !== JSON.stringify(previous)) return { ok: false, reason: "changed_during_switch" };
  const path = `${journals}/${next.epoch}`;
  save(path, { state: "planned", previous, next });
  if (previous) renameSync(`${root}/current`, `${root}/previous-${next.epoch}`);
  step("previous_moved");
  save(`${root}/current`, next);
  if (previous) unlinkSync(`${root}/previous-${next.epoch}`);
  save(path, { state: "done", previous, next });
  return { ok: true, ...next };
}

type Mail = { id: string; to: string; body: string };
/** 他者宛ては残して進む。宛先の控えを失った通知は他者宛てとみなさず、その通知だけを保留する。 */
export function receive(root: string, session: string) {
  const held: string[] = [];
  let foreign = 0;
  for (const name of readdirSync(`${root}/mail`)) {
    const binding = `${root}/binding/${name}`;
    if (!existsSync(binding)) { held.push(name); continue; }
    const mail: Mail = load(`${root}/mail/${name}`);
    if (load(binding).to !== mail.to) { held.push(name); continue; }
    if (mail.to !== session) { foreign += 1; continue; }
    unlinkSync(`${root}/mail/${name}`);
    return { mail, held, foreign };
  }
  return { mail: null, held, foreign };
}

type Request = { id: string; pr: number; head: string };
/** 同じ版への別の依頼が終わっていなければ重複とする。読めない記録があれば判断しない。 */
export function splitRequest(roots: string[], request: Request, finished: (id: string) => boolean) {
  for (const root of roots) for (const name of readdirSync(`${root}/requests`)) {
    let other: Request;
    try { other = load(`${root}/requests/${name}`); } catch { return { ok: false, reason: "unreadable" }; }
    if (other.pr === request.pr && other.head === request.head && other.id !== request.id && !finished(other.id)) {
      return { ok: false, reason: "other_request_pending" };
    }
  }
  return { ok: true };
}
