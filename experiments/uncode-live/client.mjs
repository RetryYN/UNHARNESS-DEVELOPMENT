// Bundle in packages/client-runtime, using the assembled read-only panel.
import {WsOrchestrationV2SubscribeShellRpc as rpc} from "@t3tools/contracts/rpc";
import {Effect, Layer, Stream} from "effect";
import * as Socket from "effect/socket/Socket";
import * as RpcClient from "effect/rpc/RpcClient";
import * as RpcGroup from "effect/rpc/RpcGroup";
import * as Serialization from "effect/rpc/RpcSerialization";
import {applyShellStreamEvent} from "./src/state/shellReducer.ts";
import {scopeThreadShell} from "./src/state/models.ts";
import {mountPanel} from "../../apps/web/src/components/uncode/panel.mjs";
import {followPanel} from "../../apps/web/src/components/uncode/subscription.mjs";
import key from "../../apps/web/src/components/uncode/target.json";

let connection, deliver, socket, generation = 0;
let ledger, epoch = 0;
const positions = new Map();
const follow = followPanel(mountPanel(document.body,key),key,{
  watchConnection(cb) { connection = cb; return () => {}; },
  watchShell(cb) { deliver = cb; return () => { deliver = undefined; }; },
});
window.observations = [];
window.markers = 0;
window.updates = 0;
window.revoke = () => connection({generation,lastFailure:{failureCause:"session_revoked"}});
window.disconnect = () => socket.close();
window.subscribe = port => {
  if (!Number.isInteger(port) || port < 1 || port > 65535 || socket?.readyState < 3)
    throw Error("invalid isolated socket");
  const current = ++generation, abort = new AbortController();
  const protocol = RpcClient.layerProtocolSocket().pipe(
    Layer.provide(Socket.layerWebSocket("ws://127.0.0.1:"+port).pipe(
      Layer.provide(Layer.succeed(Socket.WebSocketConstructor,url=>{
        socket = new WebSocket(url);
        socket.onopen = () => connection({generation:current,phase:"connected"});
        socket.onclose = () => {
          connection({generation:current,phase:"offline"});
          abort.abort();
        };
        return socket;
      })))),
    Layer.provide(Serialization.layerJson));
  const read = Effect.gen(function* () {
    const client = yield* RpcClient.make(RpcGroup.make(rpc));
    let snapshot, live = false;
    function receive(item) {
      if (current !== generation || abort.signal.aborted || !deliver) return;
      if (item.kind === "snapshot") {
        const {eventLogId:id,snapshotSequence:n} = item.snapshot;
        if (!id || !Number.isSafeInteger(n) || n < (positions.get(id) ?? 0)) return;
        if (snapshot && (id !== snapshot.eventLogId || n <= snapshot.snapshotSequence)) return;
        snapshot = item.snapshot;
      } else if (item.kind === "synchronized") {
        window.markers++;
        if (!snapshot || item.eventLogId !== snapshot.eventLogId ||
            item.throughSequence > snapshot.snapshotSequence) return;
        live = true;
      } else if (item.kind === "thread.updated") {
        window.updates++;
        if (!snapshot || item.sequence <= snapshot.snapshotSequence) return;
        snapshot = applyShellStreamEvent(snapshot,item);
      } else throw Error("unexpected item: "+item.kind);
      if (!live) return;
      if (ledger !== snapshot.eventLogId) {
        ledger = snapshot.eventLogId;
        epoch++;
      }
      positions.set(ledger,snapshot.snapshotSequence);
      const shells = snapshot.threads.map(row=>scopeThreadShell(key.environmentId,row));
      deliver({kind:"snapshot",generation:epoch,connection:current,session:current,
        ledger,sequence:snapshot.snapshotSequence,shells});
      window.observations.push([current,item.kind,snapshot.snapshotSequence,follow.runId()]);
    }
    yield* client[rpc._tag]({requestCompletionMarker:true}).pipe(Stream.runForEach(item=>Effect.sync(()=>{
      if (item.kind === "synchronized") window.replay = () => receive(item);
      receive(item);
    })));
  });
  Effect.runPromise(Effect.scoped(read.pipe(Effect.provide(protocol))),{signal:abort.signal})
    .catch(error=>{ if (!abort.signal.aborted) throw error; });
};
