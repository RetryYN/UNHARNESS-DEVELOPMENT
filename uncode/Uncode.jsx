import {useLayoutEffect, useRef} from "react";
import * as Option from "effect/Option";
import {environmentConnectionAtom} from "@t3tools/client-runtime/state/runtime";
import {connectionAtomRuntime} from "../../connection/runtime";
import * as Atom from "effect/reactivity/Atom";
import * as AsyncResult from "effect/reactivity/AsyncResult";
import {shellSnapshotSequence} from "@t3tools/client-runtime/state/shell";
import {environmentCatalog} from "../../connection/catalog";
import {appAtomRegistry} from "../../rpc/atomRegistry";
import {environmentShell} from "../../state/shell";
import {environmentThreadShells} from "../../state/threads";
import {mountPanel} from "./panel.mjs";
import {blockBoundary,followPanel} from "./subscription.mjs";
import key from "./target.json";

// This build is pinned to one target. Keep only the recovery boundary across
// hide/show and route remounts, never a cached row or an authorization decision.
let floor;
// A remount must not renumber a still-live session or retain the RPC object.
const sessions = new WeakMap();
let serial = 0;
// A trusted host may pass one shared createReplies instance. The stock route is read-only.
export function Uncode({route, blocked, offline, failure, replies = null, tripFor}) {
  const active = useRef(null);
  const selected = route?.environmentId === key.environmentId && route.threadId === key.threadId;
  useLayoutEffect(() => () => {
    active.current?.close();
    active.current = null;
  }, [replies, tripFor]);
  useLayoutEffect(() => {
    if (!selected || failure || blocked) {
      active.current?.close(selected ? failure : undefined);
      active.current = null;
      if (selected && failure) {
        const result = appAtomRegistry.get(environmentCatalog.stateAtom(key.environmentId));
        const shell = appAtomRegistry.get(environmentShell.stateValueAtom(key.environmentId));
        floor = blockBoundary(floor,AsyncResult.isSuccess(result) ? result.value?.generation : undefined,
          shell?.snapshot && {ledger:Option.getOrUndefined(shell.snapshot)?.eventLogId,
            generation:shell.generation,sequence:shellSnapshotSequence(shell)});
      }
      return;
    }
    if (active.current && !["revoked","connection-unavailable"].includes(active.current.status())) {
      active.current.setOffline(offline);
      return;
    }
    const connection = environmentCatalog.stateAtom(key.environmentId);
    if (floor?.blocked) {
      const result = appAtomRegistry.get(connection);
      if (!AsyncResult.isSuccess(result) || result.value?.phase !== "connected" ||
          !Number.isSafeInteger(result.value.generation) || result.value.generation <= floor.connection) return;
    }
    const shell = environmentShell.stateValueAtom(key.environmentId);
    const target = environmentThreadShells.threadShellAtom(key);
    const activeSession = environmentConnectionAtom(connectionAtomRuntime,key.environmentId);
    // A cache resume can keep both shell positions unchanged. Use only an opaque
    // local number, never pass the RPC session or its capabilities to the view.
    const frame = Atom.make(get => {
      const state = get(shell);
      if (state.status !== "live" && state.status !== "synchronizing") return null;
      const current = get(activeSession);
      const pair = AsyncResult.isSuccess(current) ? current.value : null;
      const session = pair && Option.getOrUndefined(pair[1]);
      if (!session || pair[0]?.phase !== "connected") return null;
      if (!sessions.has(session)) sessions.set(session,++serial);
      const identity = {connection:pair[0].generation, session:sessions.get(session)};
      if (state.status === "synchronizing") return {kind:"synchronizing",generation:state.generation,...identity};
      if (state.commandHistory?.synchronizedSession !== session) return null;
      const row = get(target);
      const rewind = state.commandHistory?.rewind;
      return {kind:"snapshot", generation:state.generation, sequence:shellSnapshotSequence(state),
        ...identity,
        rewind:rewind && {generation:rewind.generation, bootstrap:rewind.bootstrap},
        ledger:state.snapshot && Option.getOrUndefined(state.snapshot)?.eventLogId,
        shells:row ? [row] : []};
    });
    active.current = followPanel(mountPanel(document.body, key, {replies, tripFor}), key, {
      offline, floor, onBoundary:boundary => { floor = boundary; },
      watchConnection:notify => appAtomRegistry.subscribe(connection, result => {
        if (AsyncResult.isInitial(result)) return notify(undefined);
        notify(AsyncResult.isSuccess(result) ? result.value : null);
      }, {immediate:true}),
      watchShell:notify => appAtomRegistry.subscribe(frame, notify, {immediate:true}),
    });
  });
  return null;
}
