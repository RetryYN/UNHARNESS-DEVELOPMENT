import {readBoard, render, t3State} from "./board.mjs";

// Browser-only view of the already selected shell. Never subscribe or fetch here.
const keyFor = id => Array.from(new TextEncoder().encode(id), n => n.toString(16).padStart(2, "0")).join("");
const matchesTarget = (key, s) => s?.environmentId === key.environmentId && s.id === key.threadId;
function selected(key, shells) {
  const matches = shells.filter(s => matchesTarget(key, s));
  const s = matches[0];
  return matches.length === 1 && s.projectId === key.projectId && !s.archivedAt && !s.deletedAt &&
    !s.handoff ? s : null;
}

const staleSeconds = 60;
function observation(s, proof) {
  const runId = s.latestRun?.runId;
  let state = t3State(s.latestRun?.status);
  if (runId && s.source?.latestRunId === runId && s.source.latestRunStopRequested === true)
    state = "stopping";
  if (runId && proof?.runId === runId && proof.environmentId === s.environmentId &&
      proof.projectId === s.projectId && proof.threadId === s.id &&
      proof.terminated === true && proof.childrenTerminated === true && proof.editsSaved === true &&
      typeof proof.evidence === "string" && proof.evidence.trim()) state = "stopped";
  return {stamp:Date.parse(s.updatedAt), state};
}
export function project(key, shells, proof) {
  const s = selected(key, shells);
  return s ? boardFor(key, observation(s, proof)) : null;
}
function boardFor(key, {stamp, state, question = null}) {
  const now = new Date().toISOString();
  return readBoard({contract:"local", scope:{contract:"local", projects:[key.projectId]},
    now, stale_after_seconds:staleSeconds, sessions:[{
      environment:key.environmentId, session:key.threadId, project:key.projectId,
      title:"T3 の作業", state, connection:"connected",
      observed_at:stamp <= Date.parse(now) ? new Date(stamp).toISOString() : null,
      worker:null, model:null, run:null, question, revision:null,
      stop:state === "stopped" ? {confirmed:true,reason:null,resume:null} : null,
      verdict:null, usage:null, origin:null
    }]}, keyFor);
}

export function mountPanel(container, target, {replies, stopFor, tripFor} = {}) {
  const key = Object.freeze({...target});
  const host = document.createElement("div");
  container.append(host);
  const root = host.attachShadow({mode:"open"});
  root.innerHTML = `<style>
    button{font:600 14px system-ui;cursor:pointer;border:1px solid #78859066;border-radius:8px;
      padding:7px 14px;color:inherit;background:var(--background,Canvas)}
    button:hover{border-color:#498bc2}
    #launch{position:fixed;right:18px;bottom:12px;z-index:35;box-shadow:0 2px 8px #0002}
    dialog{margin:auto;width:min(94vw,70rem);height:min(84vh,52rem);padding:0;border:1px solid #78859066;
      border-radius:14px;color:var(--foreground,CanvasText);background:var(--background,Canvas)}
    dialog::backdrop{background:#10243a66}
    nav{position:sticky;top:0;background:inherit;border-bottom:1px solid #78859044;display:flex;
      align-items:center;justify-content:space-between;padding:12px 16px;font:700 15px system-ui}
    #notice{margin:16px;font:15px system-ui}
    #reply{padding:12px 16px;font:15px system-ui}
    #reply textarea{display:block;width:100%;box-sizing:border-box;margin:8px 0;font:inherit}
    #reply button:disabled{cursor:default}
  </style><button id="launch" type="button" hidden>UNCODE</button>
  <dialog aria-label="UNCODE"><nav>UNCODE<button type="button">T3 に戻る</button></nav>
  ${tripFor === undefined ? "" : '<p id="trip" role="status" hidden></p>'}
  <p id="notice" role="status" hidden></p>
  ${replies ? `<section id="reply" hidden><label><span id="prompt"></span>
    <textarea rows="2" autocomplete="off"></textarea></label>
    <button id="send" type="button">返信する</button> <span id="result" role="status"></span></section>` : ""}
  <p id="replyReason" role="status" hidden></p>
  <div id="content"></div></dialog>`;
  const dialog = root.querySelector("dialog"), launch = root.querySelector("#launch");
  const content = root.querySelector("#content"), notice = root.querySelector("#notice");
  let detail = false, revoked = false, run, changed = false, last;
  let observed, timer;
  const trip = tripFor === undefined ? null : root.querySelector("#trip");
  let comparing = false, tripExpiry;
  const page = container.ownerDocument ?? document;
  function resumeTrip() {
    if (dialog.open && observed && !revoked) showTrip();
  }
  if (trip) {
    page.addEventListener?.("visibilitychange", resumeTrip);
    page.defaultView?.addEventListener("pageshow", resumeTrip);
  }
  function showTrip() {
    if (!trip) return;
    clearTimeout(tripExpiry);
    trip.hidden = false;
    const snapshot = observed;
    const display = text => {
      if (snapshot === observed && trip.textContent !== text) trip.textContent = text;
    };
    if (page.hidden) {
      display("実行と版を確認できません");
      return;
    }
    if (changed) {
      display("実行が切り替わったため照合を保留しています");
      return;
    }
    let message = "実行と版を確認できません";
    if (comparing) { display(message); return; }
    comparing = true;
    try {
      if (typeof run !== "string" || !run.trim() || !validStamp()) return;
      const binding = Object.freeze({...key,runId:run,updatedAt:observed.updatedAt});
      const result = tripFor(binding, "before_departure");
      if (typeof result?.then === "function") { Promise.resolve(result).catch(() => {}); return; }
      const {checkedAt,expiresAt,outcome,revisionChecked} = result;
      const now = Date.now();
      if (!Object.keys(binding).every(k => result[k] === binding[k]) || revisionChecked !== true ||
          !Number.isSafeInteger(checkedAt) || !Number.isSafeInteger(expiresAt) ||
          checkedAt < observed.stamp || checkedAt > now || now >= expiresAt ||
          now - checkedAt > staleSeconds * 1000) return;
      if (outcome === "same") message = "選択中の実行と版は離れる前の元画面と同じです";
      else if (outcome === "changed") message = "離れる前の元画面から実行または版が変わりました";
      // Expiry invalidates this result only. Never poll a short-lived host record.
      if (snapshot === observed && dialog.open) {
        const delay = Math.min(expiresAt - now, checkedAt + staleSeconds * 1000 + 1 - now);
        tripExpiry = setTimeout(() => display("実行と版を確認できません"), delay);
      }
    } catch {
      return;
    } finally {
      comparing = false;
      display(message);
    }
  }
  const editor = replies && root.querySelector("#reply");
  const input = editor && root.querySelector("textarea"), send = editor && root.querySelector("#send");
  const reason = root.querySelector("#replyReason");
  let reply, result, draft, expiresAt, answered;
  // updatedAt dates a thread event. Only the live host can date a reply grant.
  function validStamp() {
    return observed?.stamp <= Date.now();
  }
  function showResult(value) {
    result = value;
    input.disabled = value !== "ready";
    send.disabled = !["ready","unknown"].includes(value);
    send.textContent = value === "unknown" ? "受理を照会" : "返信する";
    root.querySelector("#result").textContent = {
      ready:"", pending:"確認中", unknown:"受理は未確認です。再送せず照会してください。",
      accepted:"返信を受理しました。", blocked:"返信の記録を確認できないため、送信も照会もできません。", denied:"返信できません。質問と権限を確認してください。",
    }[value];
    if (value === "accepted" || value === "denied") input.value = "";
  }
  // Text stays a draft until the transport has taken it.
  const wasSent = identity => answered?.identity === identity && answered.claimed();
  function setReply(next, keepDraft = false) {
    if (!editor) return;
    expiresAt = next?.expiresAt;
    if (next && reply?.identity === next.identity &&
        (result === next.state || (result === "pending" && reply.state !== "pending" && next.state !== "accepted"))) return;
    // Keep one draft in this mount only. Repeated offline or incomplete frames have
    // no editor binding. The first live observation consumes or drops it.
    // Acceptance has already emptied the input. An answer this view sent is no draft.
    if (reply && input.value && (result === "ready" || !wasSent(reply.identity)))
      draft = {identity:reply.identity, value:input.value};
    // It may have been sent while this panel was disconnected.
    if (draft && wasSent(draft.identity)) draft = undefined;
    reply = next;
    input.value = draft && draft.identity === next?.identity ? draft.value : "";
    if (!keepDraft) draft = undefined;
    root.querySelector("#prompt").textContent = !next ? "" : next.state === "accepted" ? "受理済みの返信"
      : `質問（版 ${next.question.version}） ${next.question.text}`;
    editor.hidden = !detail || !next;
    // A refusal of this view's own answer no longer applies once the question is settled.
    if (next?.state === "accepted" && !changed) {
      notice.hidden = true;
      notice.textContent = "";
    }
    showResult(next?.state ?? "ready");
  }
  // After a refusal: the same question, if this view may still show it.
  function remaining(identity, states) {
    const now = replies.open({...key,runId:run},{includeAccepted:true});
    return now?.identity === identity && states.includes(now.state) ? now : null;
  }
  if (editor) send.onclick = async () => {
    if (!reply || revoked || !dialog.open || !detail || send.disabled) return;
    if ((!validStamp() && result === "ready") || Date.now() >= expiresAt) return refresh(true);
    const active = reply, check = result === "unknown";
    if (!check && !input.value.trim()) return;
    showResult("pending");
    const settling = check ? active.check() : active.submit(input.value);
    if (!check) answered = active;
    const value = await settling;
    // Reconnection may have rebound the same operation while sending or looking it up.
    // Read its current receipt instead of applying a late result to another binding.
    if (!revoked && active !== reply && active.identity === reply?.identity) return refresh(true);
    if (active === reply && !revoked) {
      // Neither a refusal because of another view nor a failed save is a lost grant.
      const now = value === "blocked" ? remaining(active.identity,["ready","blocked","pending","unknown"])
        : value === "denied" && !check && !active.claimed() && remaining(active.identity,["pending","unknown"]);
      if (now) {
        reply = now;
        expiresAt = now.expiresAt;
        showResult(now.state);
        if (!check) root.querySelector("#result").textContent = value === "blocked"
          ? "送信していません。下書きは残しています。"
          : (now.state === "pending" ? "別の画面で回答を送信中のため、" : "別の画面の回答の受理が未確認のため、") +
          "この内容は送れません。下書きは残しています。";
      } else if (value === "denied" || value === "blocked") {
        setReply(null);
        notice.hidden = false;
        notice.textContent = "返信できません。質問と権限を確認してください。";
      } else showResult(value);
      refresh();
    }
  };
  launch.onclick = () => {
    if (revoked) return;
    // Escape can close the dialog before its queued close event is delivered.
    if (detail) choose(false);
    dialog.showModal();
    refresh(true);
  };
  root.querySelector("nav button").onclick = () => {
    clearTimeout(timer);
    clearTimeout(tripExpiry);
    dialog.close();
  };
  dialog.onclose = () => {
    if (dialog.open) return;
    clearTimeout(timer);
    clearTimeout(tripExpiry);
    choose(false);
  };
  function choose(open, focus = false) {
    detail = open;
    if (editor) editor.hidden = !open || !reply;
    reason.hidden = !open || !!reply || !observed;
    reason.textContent = reason.hidden ? "" : !replies ? "返信の認証先が未接続です。"
      : observed.state === "stopping" ? "停止要求を確認中のため返信できません。"
      : !validStamp() ? "観測時刻が不明か未来のため返信できません。"
      : observed.state !== "running" ? "返信可能な実行を確認できません。"
      : "返信できません。本人認証・権限・有効な質問を確認できません。";
    if (open && changed) {
      changed = false;
      notice.hidden = true;
      notice.textContent = "";
    }
    const article = content.querySelector("article");
    article?.toggleAttribute("data-open", open);
    if (focus) {
      // Centering a tall article on focus can hide its first link under the sticky bar.
      const target = open ? article : content.querySelector(".row");
      target?.focus({preventScroll:true});
      dialog.scrollTop = 0;
    }
  }
  content.onclick = event => {
    const link = event.target.closest("a");
    if (!link) return;
    event.preventDefault();
    const open = link.classList.contains("row");
    if (open) {
      const selection = observed;
      if (trip && changed) {
        changed = false;
        notice.hidden = true;
        notice.textContent = "";
      }
      refresh(true);
      if (selection !== observed) return;
    }
    choose(open, true);
  };
  function revoke() {
    revoked = true;
    if (trip) {
      page.removeEventListener?.("visibilitychange", resumeTrip);
      page.defaultView?.removeEventListener("pageshow", resumeTrip);
    }
    unwatch?.();
    setReply(null);
    clearTimeout(timer);
    clearTimeout(tripExpiry);
    observed = undefined;
    if (trip) { trip.hidden = true; trip.textContent = ""; }
    content.replaceChildren();
    reason.hidden = true;
    dialog.close();
    host.remove();
  }
  function update(shells, live, temporary = false) {
    if (revoked) return;
    clearTimeout(timer);
    clearTimeout(tripExpiry);
    observed = undefined;
    launch.hidden = false;
    if (!live || !shells.some(s => matchesTarget(key, s))) {
      if (trip) { trip.hidden = true; trip.textContent = ""; }
      setReply(null, !live || temporary);
      reason.hidden = true;
      last = undefined;
      content.replaceChildren();
      notice.hidden = false;
      notice.textContent = live ? "概要を確認できません。現在の状態は未確認です。" :
        "接続を確認できません。実行の停止を示すものではありません。";
      return;
    }
    const shell = selected(key, shells);
    if (!shell) return revoke();
    const next = shell.latestRun?.runId ?? null;
    const binding = {...key,runId:next};
    try {
      observed = observation(shell, next && stopFor?.(binding));
    } catch {
      observed = observation(shell);
      if (observed.state !== "stopping") observed.state = null;
    }
    if (run !== undefined && run !== next) {
      changed = true;
      detail = false;
      dialog.scrollTop = 0;
    }
    if (trip) observed.updatedAt = shell.updatedAt;
    run = next;
    notice.hidden = !changed;
    notice.textContent = changed ? "実行が切り替わりました。現在の作業を選び直してください。" : "";
    refresh(true);
  }
  function refresh(rebind = false) {
    clearTimeout(timer);
    clearTimeout(tripExpiry);
    if (!observed || revoked) return;
    // A question can change independently of the shell cursor. Recheck on entry
    // and expiry, but never dispatch a stale click to a replacement question.
    if (editor && (rebind || !validStamp() || Date.now() >= expiresAt)) {
      const next = run && observed.state === "running"
        ? replies.open({...key,runId:run},{includeAccepted:true}) : null;
      if (validStamp() || next?.state !== "ready") setReply(next);
      else setReply(null, next.identity === (reply ?? draft)?.identity);
    }
    // A receipt does not prove that the run resumed. Wait for the next host state.
    const board = boardFor(key, !reply ? observed : result === "ready"
      ? {...observed,state:"waiting_reply",question:reply.question}
      : {...observed,state:"reconciling",question:null});
    // readBoard warns strictly after the threshold, at the next millisecond.
    const delay = observed.stamp + staleSeconds * 1000 + 1 - Date.parse(board.now);
    const warning = board.rows[0].observed_at && delay > 0 ? delay : Infinity;
    const expiry = expiresAt == null ? Infinity : Math.max(0,expiresAt - Date.now());
    const untilValid = editor && observed.stamp > Date.parse(board.now)
      ? observed.stamp - Date.parse(board.now) : Infinity;
    const snapshot = observed;
    showTrip();
    const wake = Math.min(warning,expiry,untilValid);
    if (snapshot !== observed) return;
    if (dialog.open && Number.isFinite(wake))
      timer = setTimeout(() => { if (dialog.open) refresh(true); }, Math.min(wake,2147483647));
    const signature = JSON.stringify(board.rows);
    if (last === signature && !changed) return;
    last = signature;
    const scroll = dialog.scrollTop;
    const active = root.activeElement;
    const focus = active === content.querySelector(".row") ? ".row" :
      active === content.querySelector("article a") ? "article a" :
      active === content.querySelector("article") ? "article" : null;
    content.innerHTML = render(board, {embedded:true,replyEnabled:!!reply});
    choose(detail);
    if (focus) content.querySelector(detail ? focus : ".row")?.focus({preventScroll:true});
    dialog.scrollTop = scroll;
  }
  // Another view can finish the same question while the shell stays unchanged.
  // refresh() rechecks this view's own grant and does nothing without a live row.
  const unwatch = replies?.watch(() => refresh(true));
  return {update, revoke};
}
