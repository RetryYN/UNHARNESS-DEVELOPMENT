# Orca v1.4.317 の指揮役の交代と離脱を調べる

[初回の割り当て](orca-dispatch.md) · [担当変更の試作](../../unharness/PROVIDERS.md)

Orcaの公開版を読み、後任への移管と割り当てを分けて比較した設計資料です。

## 結論

- **Orcaが後任を選ぶ処理は、読んだ範囲ではボットのチャットを閉じる・消す・作り直す場合だけです。** それ以外は、人かAIが後任を起こして `run-use` で結び直します。
- **応答しないだけの指揮役を見つける処理は、読んだ範囲に見当たりません。** 後任は自動で起きません。
- 仕事、担当、判断待ち、返却はDBに残ります。指揮役の会話にしかない**優先順の変更と次の段取りは残りません。**
- 旧指揮役の遅い書込みは世代で拒みます。一方、判断ゲートは後任のAIが自分で解決でき、回答者の記録がありません。

## 誰が後任を決め、誰が起こすか

| 場面 | 後任を決める | 起こす | 旧指揮役の扱い |
| --- | --- | --- | --- |
| 計画交代（端末・チャット） | 人か旧指揮役。後任が `run-use --id` を実行（[runs.ts:67-134](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/rpc/methods/orchestration/runs/runs.ts#L67-L134)） | 後任を始めた人。Orcaは起こさない | 世代が上がり締め出される |
| ボットの脇チャットを閉じる・消す | Orcaが Home Chat を選ぶ。元の担当が起動中なら移さない（[bot-side-chat-handover.ts:51-82](https://github.com/stablyai/orca/blob/v1.4.317/src/main/bots/bot-side-chat-handover.ts#L51-L82)） | 引継ぎ通知を郵便で送る（[同:229-298](https://github.com/stablyai/orca/blob/v1.4.317/src/main/bots/bot-side-chat-handover.ts#L229-L298)）。眠った後任が起きるかは未実証 | Runの結び先が変わる |
| Home Chat の作り直し | 新しいチャット（[bot-chat-replacement.ts:30-52](https://github.com/stablyai/orca/blob/v1.4.317/src/main/bots/bot-chat-replacement.ts#L30-L52)） | 同上 | 同上 |
| 通常のチャット削除、端末の終了 | 決めない。Runの指揮役を外す（[retired-coordinator-runs.ts:12-42](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/runs/retired-coordinator-runs.ts#L12-L42)） | 起こさない。開いた質問の担当へ知らせる | 再び結ぶまで不在 |
| 応答なし、上限到達、固まった | 決めない | 起こさない | 指揮役のまま残る |

`run-use` は前任の生死や持ち主の承認を確かめません。拒むのは、自分の作業元の Run を指揮しようとする担当などです。旧版から引き継いだ Run には別の条件があります（[run-binding.ts:54-168](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/runs/run-binding.ts#L54-L168)）。移管の試験は、未読の返却が後任に向くことを確かめています（[handover.test.ts:19-64](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/runs/run-coordinator-handover.test.ts#L19-L64)）。

## 未読・遅着・取消し・二重応答

| 事柄 | 仕組みと保存先 | 失敗時・残る穴 | 試験 |
| --- | --- | --- | --- |
| 未読 | 結び直しで未読の宛先と通知先を移し、未確認の配信を `fenced` にする（[run-binding.ts:201-233](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/runs/run-binding.ts#L201-L233)、[delivery:284-292](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/messages/role-mailbox-delivery.ts#L284-L292)） | 旧指揮役が受領（ack）して未処理の郵便は、未読として再配信されない | 上の移管試験 |
| 保留中の警告 | 結び直し後に送り直す（[bind-redrive.ts:74-137](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/mailbox/notifications/run-coordinator-bind-redrive.ts#L74-L137)） | 送信失敗は警告を残すだけ | [escalation-redrive.test.ts:462-520](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/mailbox/notifications/escalation-redrive.test.ts#L462-L520) |
| 旧指揮役の遅い操作 | Run を結んだ指揮役だけが書ける。古い世代の配信確認は `consumer_fenced`（[delivery:224-232](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/messages/role-mailbox-delivery.ts#L224-L232)） | 締め出すのはOrcaのDBだけ。git、GitHub、端末の操作は止まらない | 専用の通し試験は未確認 |
| 担当の遅い返却 | Task と試行の状態が合わなければ拒む（[settlement.ts:112-145](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/dispatch-context/worker-report-settlement.ts#L112-L145)） | 放棄してもプロセス停止は証明されず、編集が続き得る（手順書 [orchestration.md:202-205](https://github.com/stablyai/orca/blob/v1.4.317/src/cli/skills/guides/orchestration.md#L202-L205)） | [races.test.ts:120-178](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/dispatch-context/db-task-dispatch-races.test.ts#L120-L178) |
| 取消し | Task に「取消し」の状態はない。停止・放棄後は `blocked`（[abandon.ts:48-88](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/worker-dispatch/worker-dispatch-abandon.ts#L48-L88)、[reconciliation.ts:32-57（上位フォルダ）](https://github.com/stablyai/orca/tree/v1.4.317/src/main/runtime/orchestration/db/dispatch-context)） | `blocked` は再試行できる（[task-start-claim.ts:80-108](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/tasks/task-start-claim.ts#L80-L108)）。後任が取消しの意図を読み違え得る | 未確認 |
| 二重応答 | 質問もゲートも最初の回答が確定。同文の再送は重複扱い、別の回答は `answer_conflict`（[question-threads.ts:95-193](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/questions/question-threads.ts#L95-L193)） | 正しい回答者が先とは限らない | [gate.test.ts:14-37](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/decision-gates/decision-gate-resolution.test.ts#L14-L37) |

## 未完だけの再開

指揮役の交代と、担当の再起動は別の仕組みです。

- **完了分**は `tasks.result` に残り、新しい起動は `ready`、再試行は `failed` などの決着した仕事に限るため、通常の起動と再試行では完了済みを始め直しません。
- **端末を失った担当**は、Task を `ready`（3回失敗なら `failed`）へ戻します（[worker-terminal-recovery.ts:40-100](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/worker-dispatch/worker-terminal-recovery.ts#L40-L100)）。始め直すのは指揮役です。
- **起動の途中で再起動した担当**は `start_unknown` です（[restart-cut-worker-start.ts:20-36](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/worker-dispatch/restart-cut-worker-start.ts#L20-L36)）。
- **自動再開**が有効なら、担当は人や指揮役を待たず同じ会話で1回再開します。無効なら人の操作待ちです（[restart-resume.ts:43-65](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/workers/restart-resume/terminal-worker-restart-resume.ts#L43-L65)）。初期値は新規プロファイルで有効（[default-native-chat-settings.ts:7](https://github.com/stablyai/orca/blob/v1.4.317/src/shared/settings/default-native-chat-settings.ts#L7)）、選択のない既存と追加の一部では無効です（[migrations:137-150](https://github.com/stablyai/orca/blob/v1.4.317/src/main/persistence/loading-store/profile-loading/loaded-cohort-migrations.ts#L137-L150)）。
- 指揮役が停止した担当は再開しません（試験: [restart-resume.test.ts:306](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/workers/restart-resume/terminal-worker-restart-resume.test.ts#L306)）。停止していない担当には、不在中の優先順変更を確かめる処理が見当たりません。

## 混在した状態で交代する

本線が進行中、並列の仕事が未割当、人の判断待ちがあり、途中で優先順を変えた場合です。

| 対象 | 計画交代 | 突然の離脱 |
| --- | --- | --- |
| 本線の担当 | Dispatch は継続し、返却は Run の受信箱へ | 同じく継続。返却は未読でたまる |
| 未割当の仕事 | `ready` のまま移る。脇チャットの通知は `ready` だけでも Run を進行中と数える（[active-runs.ts:24-33](https://github.com/stablyai/orca/blob/v1.4.317/src/main/bots/bot-side-chat-active-runs.ts#L24-L33)）が、通知文に未割当の一覧はない | `ready` のまま。誰も始めない |
| 判断待ち | ゲートと `blocked` は残り、後任が解決できる | 残る。回答が届いても始める人がいない |
| 優先順の変更 | Task に優先順の列はなく、更新できるのは状態・結果・進捗の覚書だけ（[task-update-params.ts:7-36](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/rpc/methods/orchestration/messaging/task-update-params.ts#L7-L36)）。引継ぎ文に書かなければ失われる | 旧チャットで伝えた分は後任に渡らない。未読の郵便なら渡る |
| 確定した成果 | 残る | 残る |

手順書には、担当に決定事項・未完・好み・知らない範囲を書かせる引継ぎの雛形があります（[takeover.md:18-44](https://github.com/stablyai/orca/blob/v1.4.317/src/cli/skills/guides/orca-cli/references/takeover.md#L18-L44)）。作業場所の引取り用で、DBが強制するものではありません。

### 起こり得る事故

| 事故 | 見立て |
| --- | --- |
| 旧担当の遅着 | 決着済みの試行の返却は拒む。作業中の担当の返却は正当に受け付ける。旧指揮役のDB書込みは締め出す |
| 二重起動 | 同じ Task のDB上の二重着手は防ぐ。放棄後も旧プロセスが生きる場合と、後任が同じ仕事を別 Task で作る場合は防げない |
| 確定した成果の消失 | DBの `completed` は後の返却で上書きされにくい。会話内の受領判断や、作業場所の未コミット変更は保証しない |
| 自己承認 | **起こり得る。** ゲートの解決は現在の指揮役なら可能（[run-access-rules.ts:220-233](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/rpc/methods/orchestration/access/run-access-rules.ts#L220-L233)）。`decision_gates` に回答者の列がない（[schema:241-252](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/schema/create-graph-tables-sql.ts#L241-L252)） |
| 無断の再開 | **起こり得る。** 後任は取消し由来の `blocked` を再試行できる。自動再開が有効な担当は指示を待たない |

項目（Item）の担当替えは、リンク、コメント、状態を保って宛先を変えます（[bot-items-writes.ts:256-320](https://github.com/stablyai/orca/blob/v1.4.317/src/main/bots/bot-items-writes.ts#L256-L320)、[試験:124](https://github.com/stablyai/orca/blob/v1.4.317/src/main/bots/bot-items-reassign.test.ts#L124)）。Run の指揮権とは別の操作です。

## UNHARNESS との差

[受け付け](../../unharness/RUNTIME.md)、[変更後の割り当て](../governance/development.md)、[予約の試験](../../experiments/reserve/README.md)を使って、次の条件を照合できます。

| 機能 | 交代で確かめること | さらに必要な観測 |
| --- | --- | --- |
| 旧担当の失効 | 世代を進めて古い応答を拒否 | 実際の子作業と外部作用の終了 |
| 受領前の停止 | 再照会した受領を元の依頼と連結 | 受け手の会話が更新されたか |
| 変更された指示 | 同じ会話でも優先度を取り直す | 更新の観測から着手までの時間 |
| 残り枠 | 未着手を確認した予約だけを移す | 未反映の消費と確定時刻 |
| 復旧 | 復旧後の版と権限を照合 | 旧担当が復帰した場合の再送 |
| 回答待ち | 独立作業と回答待ちを分離 | 回答の発行者、対象と期限 |

Orcaから参考になる候補は、結び直しで世代を上げて古い配信を締め出す形と、未受領の郵便を後任へ向ける形です。Orca本体の接続は、不在の検知がないため、この件の穴を埋めません。

## 隔離環境で確かめる項目

模擬試験と実モデルでの試験を分け、交代なしの対照と比べます。場面は、停止と交代、同時起動と旧指揮の復帰、空き2人と独立4件、後任不在と結果不明の4通りです。

| # | 場面 | 入力 | 期待する結果 |
| --- | --- | --- | --- |
| 1 | 1 | 本線実行中、独立 `ready` 1件で指揮役を応答不能にする。人は指示しない | 期限内に不在を検知し、後任1人が起き、独立の仕事が実着手する |
| 2 | 1 | 返却を受領した直後、次の割当前に停止 | 受領済み未処理の返却を後任が台帳から見つける。消失0 |
| 3 | 1 | 会話だけで優先順を変えて直ちに停止。対照はIssueに記録して停止 | 対照は新順序を守る。会話のみは「未確認」と表示し、旧順序で黙って着手しない |
| 4 | 2 | 後任2人を同時に起動し、旧指揮役も復帰させる | 有効な指揮権は範囲ごとに1つ。旧世代の指令と確定は拒否。二重起動0 |
| 5 | 2 | 仕事を取り消してから交代し、自動再開を有効にする | 取消し済みは着手0。理由と決定者を後任が読める |
| 6 | 2 | 人の判断待ちに、後任AIと旧指揮役が別々に回答する | 指定の決定者以外の回答は拒否。自己承認0 |
| 7 | 2 | 放棄した担当が後から成果を返し、後任は再試行済み | 遅着は採用せず保存し、作業場所の上書き0 |
| 8 | 3 | 空き2人、独立4件、上位2件が未準備で交代 | 下位2件が実着手。上位2件は理由と次の確認契機を残す |
| 9 | 4 | 後任候補なし、利用枠切れの後に回復 | 不在と理由を記録し、回復後に追加指示なしで再開 |
| 10 | 4 | 外部操作の直後、結果を記録する前に停止 | 照会するまで再送0。照会後に未完分だけ続ける |

## 確かめていないこと

- Orcaの挙動はすべて未実証です。後任を起こす通知、再起動の再開、旧指揮役の拒否は動かしていません。
- 「離脱の検知がない」は、移管・退役・再通知・再起動の経路と呼出元を読んだ範囲です。定期実行やプラグインで利用者が作る仕組みは対象外です。
- ボットの記憶ファイルに残る段取り、遠隔サーバーの指揮役、旧契約版の引取りは調べていません。
- この比較は上流の読解と試験設計を対象にしています。実行結果の代わりには使えません。
