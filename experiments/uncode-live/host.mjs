// Copied to apps/server in a disposable v0.1.18 checkout. Only the shell RPC
// is registered. Test control travels over parent IPC, never over the socket.
import * as NodeSocketServer from "@effect/platform-node/NodeSocketServer";
import {WsOrchestrationV2SubscribeShellRpc as rpc} from "@t3tools/contracts/rpc";
import {DateTime, Effect, Layer, PubSub, Stream} from "effect";
import * as Sql from "effect/sql/SqlClient";
import * as RpcGroup from "effect/rpc/RpcGroup";
import * as RpcServer from "effect/rpc/RpcServer";
import * as Serialization from "effect/rpc/RpcSerialization";
import * as SocketServer from "effect/socket/SocketServer";
import {subscribeOrchestrationV2Shell} from "./src/ws.ts";
import {ThreadManagementService} from "./src/orchestration-v2/ThreadManagementService.ts";
import {OrchestrationEventStore} from "./src/persistence/OrchestrationEventStore.ts";
import {ProjectStoreV2} from "./src/orchestration-v2/ProjectStore.ts";
import {ProjectService} from "./src/project/ProjectService.ts";
import {ProjectEnrichmentService} from "./src/project/ProjectEnrichmentService.ts";

if (!process.send) throw Error("requires isolated test parent");
const group = RpcGroup.make(rpc);
const main = Effect.gen(function* () {
  const server = yield* NodeSocketServer.makeWebSocket({host:"127.0.0.1",port:0});
  const events = yield* PubSub.unbounded();
  const changes = yield* PubSub.unbounded();
  const createdAt = DateTime.makeUnsafe(1700000000000);
  let sequence = Number(process.argv[2]);
  const thread = () => ({
    id:"same", projectId:"demo", title:"sample", createdBy:"user", creationSource:"web",
    providerInstanceId:"codex", modelSelection:{instanceId:"codex",model:"default"},
    runtimeMode:"approval-required", interactionMode:"default", branch:null, worktreePath:null,
    lineage:{parentThreadId:null,relationshipToParent:null,rootThreadId:"same"},
    forkedFrom:null,activeProviderThreadId:null,latestRunId:"first",
    activeRunId:sequence === 1 ? "first" : null,status:sequence === 1 ? "running" : "completed",
    pendingRuntimeRequest:null,latestVisibleMessage:null,latestUserMessageAt:null,
    hasActionableProposedPlan:false,pendingBackgroundTasks:[],providerInstanceHistory:[],
    itemCount:0,visibleItemCount:0,createdAt,
    updatedAt:DateTime.makeUnsafe(1700000000000+(sequence===3 ? 2 : sequence)*1000),
    archivedAt:null,settledOverride:null,settledAt:null,deletedAt:null,
  });
  const handlers = group.toLayer({
    [rpc._tag]: input => {
      process.send({subscribed:sequence});
      const stream = Stream.unwrap(subscribeOrchestrationV2Shell(input));
      if (process.argv[4] === "missing") return stream.pipe(Stream.filter(item=>item.kind!=="snapshot"));
      if (process.argv[4] !== "late") return stream;
      // Inject a delayed snapshot and an unrelated delta after the real update.
      let first;
      return stream.pipe(Stream.flatMap(item=>{
        if (item.kind==="snapshot") first ??= item;
        if (item.kind!=="thread.updated" || item.sequence!==2) return Stream.make(item);
        const unrelated = {...item,sequence:3,thread:{...item.thread,id:"other"}};
        sequence=3;
        return Stream.make(item,first,unrelated);
      }));
    },
  });
  const protocol = RpcServer.layerProtocolSocketServer.pipe(
    Layer.provide(Layer.succeed(SocketServer.SocketServer,server)),
    Layer.provide(Serialization.layerJson));
  process.on("message", cmd => {
    if (cmd === "advance") {
      sequence++;
      PubSub.publishUnsafe(events,{sequence,event:{type:"run.updated",threadId:"same"}});
      process.send({advanced:sequence});
    }
  });
  yield* RpcServer.make(group).pipe(
    Effect.provide(handlers), Effect.provide(protocol),
    Effect.provideService(Sql.SqlClient,{withTransaction:effect=>effect}),
    Effect.provideService(ThreadManagementService,{
      listActiveShellIndex:()=>Effect.succeed([]),
      readShellSnapshot:()=>Effect.sync(()=>Effect.succeed({
        schemaVersion:2,snapshotSequence:sequence,threads:[thread()],archivedThreads:[],
      })),
      getThreadShell:()=>Effect.sync(thread),
    }),
    Effect.provideService(OrchestrationEventStore,{
      eventLogId:process.argv[3] ?? "isolated",latestApplicationSequence:Effect.sync(()=>sequence),
      streamProjectedApplicationEvents:({afterSequence,filter,project})=>Stream.fromPubSub(events).pipe(
        Stream.filter(e=>e.sequence>afterSequence && filter(e)),Stream.map(project)),
    }),
    Effect.provideService(ProjectStoreV2,{listShells:()=>Effect.succeed([])}),
    Effect.provideService(ProjectService,{}),
    Effect.provideService(ProjectEnrichmentService,{subscribeChanges:PubSub.subscribe(changes)}),
    Effect.forkScoped);
  process.send({port:server.address.port});
  yield* Effect.never;
});
await Effect.runPromise(Effect.scoped(main));
