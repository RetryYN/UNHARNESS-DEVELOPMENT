# 配役・利用枠の予測・予約と精算の境界

2026年12月24日　[要件ごとの結果](README.md) · [固定版の追試](probe.py) · [サブスクリプションを扱う7候補](limits.md)

## 一番近い構成と異なる点

**[AgentCompass-Router](https://github.com/akiiwa-games/AgentCompass-Router/blob/fd5932cd08777fa9f7d75ece5e72676dd736cda5/README.md#L75-L79)（[MIT](https://github.com/akiiwa-games/AgentCompass-Router/blob/fd5932cd08777fa9f7d75ece5e72676dd736cda5/LICENSE)）は、タスクの特徴、モデルと推論設定、アカウント、短期・週次枠、消費ペースを合わせて扱います。** 既にこの設計を持つので、スコアリング一式の新規開発は後回しにします。公開順位を基にした適性、タスク説明の分類、利用枠の推定は、対象版の受入結果と利用者の委任を別途照合してから使います。候補取得のために実際のタスク本文を別のモデルへ送る許可も別に確認します。

固定したソースのうち下記の計算に必要な6関数と別名表だけをメモリ上で実行しました。CLI、全候補の生成、実アカウント読取、フック、実行依頼は使っていません。

| 対象 | 入力と実測結果 | 組み合わせる時の判断 |
| --- | --- | --- |
| [候補の順位](https://github.com/akiiwa-games/AgentCompass-Router/blob/fd5932cd08777fa9f7d75ece5e72676dd736cda5/skills/agent-compass/scripts/candidate_ranking.py#L15-L35) | 2候補ずつ4組。総合点が高ければ1時間待つ候補が勝ち、同点では開始待ちの少ない方、残量ペースに余裕がある方、完了までが短い方が順に優先されました | 実装を止めてよい時間が明示されている場合は、待ち・引継ぎ込みで間に合う候補に絞ってから順位を参照します。点数だけで必須不合格を覆しません |
| [枠の別名](https://github.com/akiiwa-games/AgentCompass-Router/blob/fd5932cd08777fa9f7d75ece5e72676dd736cda5/skills/agent-compass/scripts/quota_pools.py#L15-L24) | 定義がある場合、seven_dayとusage-10080mは同じusage、usage-300mはfive_hourに解決 | 同じ枠の二重予約を防ぐ参考。時間の長さだけで異なるアカウント、モデル専用枠や契約を統合しません |
| [作業中の控除](https://github.com/akiiwa-games/AgentCompass-Router/blob/fd5932cd08777fa9f7d75ece5e72676dd736cda5/skills/agent-compass/scripts/quota_pools.py#L26-L89) | 同じ担当の時刻なし2記録に異なるIDを与えると、新しい側として判定した1件を残しました。稼働中の見積りはリース期間等を確認して反映します | UNHARNESSで別操作なら未精算が2件存在し得ます。[別IDと再送の対照](test_collision.py)では3ポイントずつの2件と先頭の再送で、控除は計6ポイントでした |
| [回復後の仮定](https://github.com/akiiwa-games/AgentCompass-Router/blob/fd5932cd08777fa9f7d75ece5e72676dd736cda5/skills/agent-compass/scripts/quota_pools.py#L321-L364) | 週168時間、前日回復予定。通常は未確認、読取元が稼働していなかった記録のある条件では残り100%と推定印を返しました | この推定は予測専用。公式残量や利用者が指定した保護枠の確定には使いません。関数の返り値だけから実際の起動可否は断定できません |

## 共有予約を外部化できる範囲

| 部品・固定版 | 実装と調査結果 | 採否 |
| --- | --- | --- |
| Cycles [プロトコル](https://github.com/runcycles/cycles-protocol/blob/f32a1698fd5db429d7935e19d54c891efb54c40d/LICENSE)・[サーバー](https://github.com/runcycles/cycles-server/blob/bf4a4fbc5669190eaee6ca8099916921bbcc43f6/LICENSE)（Apache-2.0） | [予約](https://github.com/runcycles/cycles-protocol/blob/f32a1698fd5db429d7935e19d54c891efb54c40d/merged/cycles-openapi-protocol-merged.yaml#L709-L760)、[確定・解放](https://github.com/runcycles/cycles-protocol/blob/f32a1698fd5db429d7935e19d54c891efb54c40d/merged/cycles-openapi-protocol-merged.yaml#L949-L1023)、対象階層と同一操作のキー。[サーバーの予約処理](https://github.com/runcycles/cycles-server/blob/bf4a4fbc5669190eaee6ca8099916921bbcc43f6/cycles-protocol-service/cycles-protocol-service-data/src/main/resources/lua/reserve.lua#L152-L192)は一つの見積単位で複数階層を照合。[確定処理](https://github.com/runcycles/cycles-server/blob/bf4a4fbc5669190eaee6ca8099916921bbcc43f6/cycles-protocol-service/cycles-protocol-service-data/src/main/resources/lua/commit.lua)は実消費を扱います | 複数端末から一つの権限サービスを使う段階の比較候補。単一端末にサーバーを追加しません。期限切れと実際の未起動は別です |
| LiteLLM v1.115.0（[対象範囲MIT、enterpriseは別](https://github.com/BerriAI/litellm/blob/ef506e3adba5ac880e315514593d6fa479cfe146/LICENSE)） | [推論前の仮押さえ](https://github.com/BerriAI/litellm/blob/ef506e3adba5ac880e315514593d6fa479cfe146/litellm/proxy/spend_tracking/budget_reservation.py#L272-L354)、[取消時の照合](https://github.com/BerriAI/litellm/blob/ef506e3adba5ac880e315514593d6fa479cfe146/litellm/proxy/spend_tracking/budget_reservation.py#L588-L656)。設定によってサブスクリプションの転送は仮押さえ対象外。[公式説明](https://docs.litellm.ai/docs/proxy/budget_reservation)では価格不明、共有ストアの有無などにも影響されます | 従量APIを既に経由させている場合だけ比較。定額CLIの残量と用途別確保を一括委任しません。プロキシとホストが同じ利用を二重予約しないようにします |
| Tollgate（Rust、[MIT](https://github.com/sakura-sky/tollgate/blob/61b05a0baa408e3a6cf5b2cab3f29e86a692a1de/LICENSE)） | [事前の確保と精算](https://github.com/sakura-sky/tollgate/blob/61b05a0baa408e3a6cf5b2cab3f29e86a692a1de/src/budget.rs#L342-L425)、[毎週の区切り](https://github.com/sakura-sky/tollgate/blob/61b05a0baa408e3a6cf5b2cab3f29e86a692a1de/src/budget.rs#L45-L59)。上限が適用される全対象を照合します。週はISO週です | 上限競合の対照に使用。回復が契約ごとに異なる用途には週の切替を流用しません |
| TokenOps（[MIT](https://github.com/theagentplane/tokenops/blob/448e856aee8977c44f2774fa2abdbf5a335f590f/LICENSE.txt)） | [直近の利用ペースの警告](https://github.com/theagentplane/tokenops/blob/448e856aee8977c44f2774fa2abdbf5a335f590f/src/tokenops/framework/policies/budget_pace.py#L37-L65)は[上限到達時の停止](https://github.com/theagentplane/tokenops/blob/448e856aee8977c44f2774fa2abdbf5a335f590f/docs/policies/cost_budget.md)と分離。対象は実行ごとの費用です | 通常作業を止めずにペースを通知する設計を参照。週全体の利用量取得や資源予約は別です |

**Cyclesの追試。** 固定版のOpenAPI 3.1の要求形式に8件を照合しました。単一の内部ポイント、トークンの各予約、精算、解放、延長の5件は形式に適合しました。異なる単位の配列、一つの予約への見積り欄の追加、独自の週次割合単位は3件とも不適合です。[単位の定義](https://github.com/runcycles/cycles-protocol/blob/f32a1698fd5db429d7935e19d54c891efb54c40d/merged/cycles-openapi-protocol-merged.yaml#L440-L472)・[対象階層](https://github.com/runcycles/cycles-protocol/blob/f32a1698fd5db429d7935e19d54c891efb54c40d/merged/cycles-openapi-protocol-merged.yaml#L501-L519)も確認しました。単一の階層型予算を扱えても、同じ依頼の「残り3ポイントと親の残り1回」を別々に確保すると、途中失敗で片方だけが残り得ます。今回の検証は公開スキーマまでです。リモートサービスや同時処理の実証には数えません。

残り3製品はソースと仕様の照合です。新しい採用、配布、アカウント接続、課金を行っていません。
