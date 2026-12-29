# Orca v1.4.317 の初回割当と通知を調べる

[部品を比較する手順](chimera.md) · [後任への引き継ぎ](orca-succession.md)

対象の場面は1件です。**本線のCI中で、着手できる独立した仕事も空いた担当もあるのに、初回の割当も通知もない。** 進行役の交代と離脱は次の件にします。

## 結論

- **v1.4.317 で ready の Task を選んで始めるのは、指揮役のAIです。** AIが起こされなければ、始める経路は読んだ範囲に見当たりません。自動で配るループは残っていますが、呼び出し口は引退しています。
- 二重の着手は、DBの条件つき更新で防いでいます。実際に着手したかは、送信とは別に確かめています。
- 「待機中の再確認」は、この場面を拾いません。対象は、メモだけの Waiting が3日続いた項目です。
- UNHARNESSで試せるのは、通知とは別に[次の作業を選ぶ処理](../../tools/next_work.py)と、[進行役による再照合](../governance/development.md)を組み合わせる方法です。

## 読み方と区別

対象は公開リポジトリのタグ `v1.4.317`（コミット `5a2408883302b8630fb6552c7cfda6ee25221fda`、MIT）です。

| 区分 | この文書での扱い |
| --- | --- |
| コードから読めること | 特記がなければこれです |
| 文書の仕様 | 「手順書」と書いた箇所。Orcaに同梱された指揮役向けの文章です |
| 実際に動かした結果 | ありません。Orcaは導入も実行もせず、試験も読んだだけです |
| 別版の機能 | 調べていません |

## 誰が選び、予約し、着手を確かめるか

| 段階 | 担う主体と動き | 保存先・入出力 | 失敗した時 |
| --- | --- | --- | --- |
| 依存の解除 | 依存先が成功で完了すると、同じ更新の中で子を `pending` から `ready` にする（[task-store.ts:214-240](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/tasks/task-store.ts#L214-L240)、[attempt-task-settlement.ts:34-48](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/dispatch-context/attempt-task-settlement.ts#L34-L48)） | `orchestration.db` の `tasks`。通知は作らない | 失敗の完了では子は `pending` のまま |
| 候補を選ぶ | 指揮役のAI。手順書は「起こされるたびに `task-list --ready` の Task を始める」（[coordinator-loop.md:15](https://github.com/stablyai/orca/blob/v1.4.317/src/cli/skills/guides/orchestration/references/coordinator-loop.md#L15)）、同時は約4件で、始めたらターンを終える（[orchestration.md:53-61](https://github.com/stablyai/orca/blob/v1.4.317/src/cli/skills/guides/orchestration.md#L53-L61)） | 一覧は作成順（[task-store.ts:142-147](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/tasks/task-store.ts#L142-L147)）。Task に優先度の列はない | AIが始め忘れても、拾う処理は見当たらない |
| 判断を待つ | 指揮役か担当がゲートを作り、Task を `blocked` にする。最初の回答が確定する（[decision-gate-store.ts:22-158](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/decision-gates/decision-gate-store.ts#L22-L158)） | `decision_gates`（質問、選択肢、回答、時刻） | 監督中の担当が動いていれば作れない。違う回答の上書きは拒否（[試験:14-98](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/decision-gates/decision-gate-resolution.test.ts#L14-L98)） |
| 予約する | 起動の要求を受けた側。新規は `ready` だけを通し、再試行は前の試行の決着を確かめる（[task-start-claim.ts:19-115](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/tasks/task-start-claim.ts#L19-L115)）。端末へ渡す経路は条件つき INSERT（[dispatch-row-writer.ts:71-101](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/dispatch-row-writer.ts#L71-L101)） | `dispatch_contexts`。`ready` から `dispatched` へ | 競合した側は型のある拒否。3回失敗した Task は再試行しない |
| 送る | 依頼文を担当へ渡し、段階を `dispatch_input` にする（[worker-start-readiness-settlement.ts:74-127](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/rpc/methods/orchestration/worker/start/readiness/worker-start-readiness-settlement.ts#L74-L127)） | `worker_dispatches` | 失敗は段階名つきで返し、手順書は再実行を禁じる |
| 着手を確かめる | ターン開始の観測か、依頼文の取得で `observed`。観測できない型の担当は受理だけで `ready` にする（[worker-start-turn-observation.ts:21-57](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/rpc/methods/orchestration/worker/start/readiness/worker-start-turn-observation.ts#L21-L57)） | `ready` か `start_unknown`（[settlement:168-222](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/rpc/methods/orchestration/worker/start/readiness/worker-start-readiness-settlement.ts#L168-L222)） | 未観測は再送せず、指揮役へ1回知らせる（[unconfirmed-worker-start.ts:48-103](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/workers/turn-stops/unconfirmed-worker-start.ts#L48-L103)） |
| 返却と検収 | 担当の `worker_done` で Task が完了し、子が進む。検収の状態は別にない。手順書は、問題を併記した成功でも子が進むと明記（[orchestration.md:179-184](https://github.com/stablyai/orca/blob/v1.4.317/src/cli/skills/guides/orchestration.md#L179-L184)） | `tasks.result`、指揮役宛ての受信箱 | 失敗は `failed` |

自動で配るループは2秒ごとに ready を取り、空いた端末へ渡します（[coordinator.ts:164-170, 232-309](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/coordinator/coordinator.ts#L164-L309)）。起動元は `orchestration.run` だけです（[gates.ts:19-61](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/rpc/methods/orchestration/gates/gates.ts#L19-L61)）。このメソッドは引退一覧にあり（[orchestration-rpc-contract.ts:50](https://github.com/stablyai/orca/blob/v1.4.317/src/shared/orchestration/orchestration-rpc-contract.ts#L50)）、RPCの受付で `command_retired` として拒否されます（[orchestration-contract-fence.ts:23-41](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/rpc/orchestration/compatibility/orchestration-contract-fence.ts#L23-L41)）。引退の理由は調べていません。

### 時刻の記録

依頼の比較には、依存解除・予約・送信・実着手・検収の時刻が別々に要ります。

| 時刻 | Orcaの記録 |
| --- | --- |
| 依存解除 | `tasks` に列がない（`created_at` と `completed_at` だけ）。依存先の完了時刻から推定する |
| 予約 | `dispatch_contexts.dispatched_at`。`worker-start` では `pending` の挿入時に入る（[dispatch-row-writer.ts:103-115](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/dispatch-row-writer.ts#L103-L115)） |
| 送信・実着手 | 専用の列は見当たらない。`worker_dispatches.updated_at` は上書きされ、`brief_fetched_at` は依頼文を取得した担当だけ |
| 検収 | 状態も時刻もない |

`dispatched_at` を実着手の時刻には使えません。

## 3通りの比較（コードからの推定、未実証）

同じ入力を使います。本線の Task M は実行中でCI待ち、依存のない Task I は `ready`、並列の枠に空きがある状態です。Orcaの `worker-start` は起動のたびに担当を作るので、「空いた担当」は並列の空き枠に当たります。

| 場面 | I はどうなるか |
| --- | --- |
| 通知なし | 指揮役が始めずにターンを終えていれば、そのままになる。`ready` になったこと自体は誰も起こさない |
| 完了通知あり | 別の担当の `worker_done` などで指揮役が起き、手順に従えば始める。眠った指揮役を郵便で起こす試験はある（[slept-mailbox-wake.test.ts:456-580](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/mailbox/routing/slept-mailbox-wake.test.ts#L456-L580)）。始めるかはAIの判断で、通知の文章処理に新しい ready の一覧は見当たらない |
| 正当な待機 | I に判断ゲートがあれば `blocked` で、予約の条件から外れる。M のCI待ちは Task の状態にならず、I を止めも起こしもしない |

判断ゲートの解決は `ready` か `pending` へ戻すだけで（[decision-gate-store.ts:119-158](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/decision-gates/decision-gate-store.ts#L119-L158)）、解決の処理は郵便を作りません。回答後の Task も同じく放置され得ます。

## Bots の項目から起きる経路

Orchestration の Task と Bots の項目（Item）は別の保存先です。項目は `bot-items.sqlite` にあり、項目どうしの依存はありません。

| 経路 | 拾う状態 | 拾わない状態 | 失敗した時 | 試験 |
| --- | --- | --- | --- | --- |
| 3日後の再確認（[check-back.ts:49-111](https://github.com/stablyai/orca/blob/v1.4.317/src/main/bots/bot-item-waiting-check-back.ts#L49-L111)、[SQL:13-48](https://github.com/stablyai/orca/blob/v1.4.317/src/main/bots/bot-item-waiting-check-back-sql.ts#L13-L48)） | Waiting、担当ボットが停止中でない。1回の待機につき1回コメント | Planned、In progress、Needs you、有効な自動実行やPR監視つき、延期中、利用枠待ち、3日未満 | 15分に1回まで。アプリの定期実行が動く間だけ（[runtime:52-57](https://github.com/stablyai/orca/blob/v1.4.317/src/main/bots/bot-look-around-runtime.ts#L52-L57)） | [waiting.test.ts:153-234](https://github.com/stablyai/orca/blob/v1.4.317/src/main/bots/bot-items-waiting.test.ts#L153-L234) |
| 未稼働の注意（[active-work.ts:103-122, 143-144](https://github.com/stablyai/orca/blob/v1.4.317/src/main/bots/bot-active-work.ts#L103-L144)） | 動く担当も有効な待ちもない In progress | 起こす処理ではない。担当チャットのターンが始まる時に添えるだけ | 読めなければ、その回は添えない | [active-work.test.ts:28-42](https://github.com/stablyai/orca/blob/v1.4.317/src/main/bots/bot-active-work.test.ts#L28-L42) |
| Look around（初期値は平日4時間ごと、[bot-look-around.ts:58-63](https://github.com/stablyai/orca/blob/v1.4.317/src/shared/bots/bot-look-around.ts#L58-L63)） | 持ち主を待つ事柄を読み、次の一手を提案する | 割り当てない。読取り専用（[prompt.ts:63-73](https://github.com/stablyai/orca/blob/v1.4.317/src/main/bots/bot-look-around-prompt.ts#L63-L73)）。停滞扱いは5日から | 失敗が続くと止める | 未確認 |
| PR監視 | 監視中のPRのCI成否やレビュー | CIの実行中 | 回数の上限で一時停止 | [pr-watch-policy.test.ts](https://github.com/stablyai/orca/blob/v1.4.317/src/main/bots/bot-pr-watch-policy.test.ts) |

手順書は、Waiting にする前に起こす手段を用意するよう求め、なければ3日後に確認するとします（[items.md:42](https://github.com/stablyai/orca/blob/v1.4.317/src/cli/skills/guides/orca-cli/references/items.md#L42)）。独立した仕事を Planned のまま置くと、再確認の対象になりません。

予約と着手の試験は、[同時の権限確保](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/dispatch-context/db-task-dispatch-races.test.ts#L203)、[依頼なしの dispatched 拒否（上位フォルダ）](https://github.com/stablyai/orca/tree/v1.4.317/src/main/runtime/orchestration/db/dispatch-context)、[依存とゲート](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/db/decision-gates/decision-gate-resolution.test.ts#L39-L51)、[未観測の着手](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/workers/turn-stops/unconfirmed-worker-start.test.ts#L17-L122)にあります。「通知のない ready を拾う」試験は見当たりませんでした。

## 正当な待機を起こさない条件

次は UNHARNESS 向けの案です。仕事ごとに、直前の一覧ですべて満たす時だけ起こします。

| 条件 | 満たさない例 | Orcaの扱い |
| --- | --- | --- |
| 依存と原指示の版がそろう | 前提未完、指示の変更 | 依存だけを `pending` で表す |
| CI待ちはその成果を使う仕事だけに掛ける | M のCI待ちで I まで止める | Task の状態にない。項目の Waiting とPR監視で表す |
| 有効な委任がある | 期限切れ、停止、配備などの別権限 | 担当の承認待ちは担当単位。仕事の割当条件にはない |
| 利用枠と並列枠がある | 上限到達、再開時刻の前 | 利用枠待ちは再確認から除外。金額の予算は読んだ範囲にない |
| 人の判断を待っていない | 未回答の質問 | Task はゲートで `blocked`、項目は Needs you |
| 担当の空きを確認できる | 写しが古い、未受領の返却がある | 端末の接続と占有を見る（引退ループだけ） |
| 同じ仕事と範囲の予約がない | 別の担当が予約済み、着手が結果不明 | 予約の条件と `start_unknown` |

不明は空きや許可とみなさず、理由を残して保留します。ゲートの付け直し処理は引退ループからしか呼ばれないため（[coordinator-decision-gates.ts:74-84](https://github.com/stablyai/orca/blob/v1.4.317/src/main/runtime/orchestration/coordinator/decision-gates/coordinator-decision-gates.ts#L74-L84)）、判断待ちを状態1つに頼らず、未回答の記録を直接見る必要があります。

## UNHARNESS との差と選択肢

通知を取りこぼす場合は、作業の準備、担当の選択、予約、依頼、着手、受領のどこで止まるかを分けて観測します。

| 既存機能 | 対象 | 別途確認すること |
| --- | --- | --- |
| [工程制御](../../tools/development.py) | 巡回ごとの候補の再選択と依頼 | 許可済みの操作がないときの理由表示 |
| [作業の選択](../../tools/next_work.py) | 依存関係・版・担当・優先度 | 実際の起動、CIと消費枠 |
| [予約](../../experiments/reserve/README.md) | 作業と残り枠 | 送信後の受領と実際の着手 |
| [指示の監視](../../tools/instruction_watch.py) | 新しい指示と受領 | 指示の採否と着手 |
| [担当変更](../../unharness/PROVIDERS.md) | 未着手分の返却 | 未確定の外部作用 |
| [再割当](../governance/development.md) | 空いた担当の選択 | 予約消失と通知遅延の区別 |

既存処理を使う場合も、起動指示の送信と受け手側の着手を別々に記録します。

| 部品 | 案 | 依存・ライセンス | 維持の負担 | 外し方 |
| --- | --- | --- | --- | --- |
| 候補の選定と予約 | 既存で足りる（next_work、reserve） | Python標準とSQLite、Git | 現行のまま | 追加なし |
| 通知なしの定期起動 | 既存で足りる見込み（進行役の巡回） | 管理機の常駐 | 常駐の監視と、操作が未用意の時の理由づけは独自実装が要る | 巡回を止めれば手動の選定に戻る |
| 送信と実着手の分離 | 考え方だけ部分移植（未観測は再送せず1回通知） | コードは写さない想定。写すならMIT表示 | 担当の種類ごとの観測方法 | 追加する記録を読まなければ現行に戻る |
| Orcaを指揮基盤に接続 | 外部接続 | Electronアプリの常駐、専用DB、担当CLI、MIT | 版つき手順書と契約版への追随 | 進行中の Task と担当を書き出して移す。この場面はAIの起床に頼るまま |
| 3日後の再確認 | 見送り | Bots の項目一式 | 項目の状態を二重に保つ | 追加しない |
| 引退した自動ループ | 見送り | 端末一覧とOrcaのDB | 上流で呼べない処理を保守する | 追加しない |

## 交代と離脱を調べるときの参照先

| 論点 | 箇所（`src/main/` 以下） |
| --- | --- |
| 後任への移管 | `runtime/orchestration/db/runs/run-coordinator-handover.ts`（74行）と同名の試験 |
| 後任不在 | 同 `db/runs/retired-coordinator-runs.ts`、`legacy-coordinator-mail-takeover.ts` |
| 引継ぎ後の再通知 | `runtime/orchestration/mailbox/notifications/run-coordinator-bind-redrive.ts`、`restored-mail-redrive.ts` |
| 再起動 | `runtime/orchestration/workers/restart-resume/terminal-worker-restart-resume.ts` と試験、`db/worker-dispatch/restart-cut-worker-start.ts` |
| 担当の変更 | `bots/bot-items-reassign.test.ts` |

## 確かめていないこと

- Orcaを動かしていません。指揮役が実際に始め忘れる頻度、郵便で起きるまでの時間、定期実行の挙動は未実証です。
- 「経路がない」は、ready の Task を読む処理の検索と上記ファイルの読解に基づきます。プラグインや利用者が作る自動実行は対象外です。
- 別版、遠隔サーバー、SSH・WSL上の担当は調べていません。
- UNHARNESS側の道具は、この調査では実行していません。
