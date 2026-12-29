# サブスクリプション残量・配役・週次予測のOSS照合

2026年12月24日　[要件と配布方針](../../OSS.md) · [既存の配役と台帳](../../unharness/PLACEMENT.md) · [T3の観測範囲](../shadow/T3.md)

**Orca Usage Governorは、実際の作業結果を次の配役に戻し、複数端末で利用枠を照合する例として近い実装です。** 比較した7件では、UNHARNESSが必要とする独立採点・利用者の用途別保護・未反映分の精算を一緒に置換できる根拠は得られませんでした。今回の扱いは挙動と設計の参照です。依存追加・コードの同梱・本体への接続はありません。

## 固定版と責務

各行のソースとライセンスは同じコミットを指します。ライセンス欄は調査時のルート文書の識別です。間接依存やデータセットの再配布審査は別に必要です。

| OSS | 公式実装で確認した範囲 | UNHARNESSへの判断 |
| --- | --- | --- |
| mculp/orca-usage-governor · [MIT](https://github.com/mculp/orca-usage-governor/blob/a9d47392f4f7bebcc00f813c7dccef2a911bd734/LICENSE) | [同一契約の端末間補完とAGの別枠](https://github.com/mculp/orca-usage-governor/blob/a9d47392f4f7bebcc00f813c7dccef2a911bd734/src/core/quotas.mjs#L288-L398)、[候補の並列数・使用ペース・品質補正](https://github.com/mculp/orca-usage-governor/blob/a9d47392f4f7bebcc00f813c7dccef2a911bd734/src/core/governor.mjs#L136-L204)、[初回通過・QA・手戻り・起動信頼度](https://github.com/mculp/orca-usage-governor/blob/a9d47392f4f7bebcc00f813c7dccef2a911bd734/src/core/scorecard.mjs#L654-L715)。[Orca v2プラグイン、CLI、MCP](https://github.com/mculp/orca-usage-governor/blob/a9d47392f4f7bebcc00f813c7dccef2a911bd734/README.md#L1-L19) | 読み取り障害時の別端末の検証、実作業からの劣化検知を参考にします。[条件が合わなければ広い集計へ移る挙動](https://github.com/mculp/orca-usage-governor/blob/a9d47392f4f7bebcc00f813c7dccef2a911bd734/src/core/scorecard.mjs#L799-L819)は工程別の自動昇格に使いません。実際に接続するOrcaの版・API適合は未検証です。 |
| CrazyToto/quota-boss · [MIT](https://github.com/CrazyToto/quota-boss/blob/8291b08f7c55412e7ec5831f407bd2eb788e49f4/LICENSE) | [モデル・課題カテゴリ・難度・推論設定別の実績補正と残枠予測](https://github.com/CrazyToto/quota-boss/blob/8291b08f7c55412e7ec5831f407bd2eb788e49f4/scripts/route.js#L115-L178)。[委譲の負担と努力量別消費](https://github.com/CrazyToto/quota-boss/blob/8291b08f7c55412e7ec5831f407bd2eb788e49f4/scripts/route.js#L18-L42)には推計もあります。 | 実績が少ない段階での再評価の優先順と、親から外部CLIを起動する時の再読コストを参照します。事前の期待値を独立採点の合格や実請求に換算しません。 |
| kevin1chun/schmear · [MIT](https://github.com/kevin1chun/schmear/blob/77e81477cc18894d8de964a31fcfe179e62c8991/LICENSE) | [主担当の余力と回復までの時間](https://github.com/kevin1chun/schmear/blob/77e81477cc18894d8de964a31fcfe179e62c8991/src/router.ts#L43-L88)、[全体枠とモデル固有枠・並列件数](https://github.com/kevin1chun/schmear/blob/77e81477cc18894d8de964a31fcfe179e62c8991/src/router.ts#L145-L201)、[AGグループの読取](https://github.com/kevin1chun/schmear/blob/77e81477cc18894d8de964a31fcfe179e62c8991/src/agents/agy.ts#L274-L318)。 | 上位の共通枠が尽きた場合を反例に追加します。[回復直前の保護緩和と予定時刻に通常枠を満額扱いする例](https://github.com/kevin1chun/schmear/blob/77e81477cc18894d8de964a31fcfe179e62c8991/test/router.test.ts#L94-L178)は利用者の保護と衝突するため採りません。 |
| kunchenguid/quota-axi · [MIT](https://github.com/kunchenguid/quota-axi/blob/b32c69d948ccdc55e0a0acb2c1980d7e7522d87d/LICENSE) | [AGのグループ×期間](https://github.com/kunchenguid/quota-axi/blob/b32c69d948ccdc55e0a0acb2c1980d7e7522d87d/src/providers/agy.ts#L722-L759)と[グループ固有ID](https://github.com/kunchenguid/quota-axi/blob/b32c69d948ccdc55e0a0acb2c1980d7e7522d87d/src/providers/agy.ts#L831-L853)、[複数期間で先に尽きる枠と不明の区別](https://github.com/kunchenguid/quota-axi/blob/b32c69d948ccdc55e0a0acb2c1980d7e7522d87d/src/pace.ts#L107-L248)、[境界例](https://github.com/kunchenguid/quota-axi/blob/b32c69d948ccdc55e0a0acb2c1980d7e7522d87d/test/pace.test.ts#L400-L507)。 | 外部の同じモデル表示が同じ枠を意味するとは限りません。識別は契約・提供元側の枠ID・対象期間で行い、名称による分類を拘束条件にしません。 |
| surlymochan/swrm（旧openswarm） · [Apache-2.0](https://github.com/surlymochan/swrm/blob/4f63d5b3579966b2428afd5b03a99fd448c83e1b/LICENSE) | [消費ペースと推論量](https://github.com/surlymochan/swrm/blob/4f63d5b3579966b2428afd5b03a99fd448c83e1b/bin/openswarm#L4675-L4729)、[難度・査読経路](https://github.com/surlymochan/swrm/blob/4f63d5b3579966b2428afd5b03a99fd448c83e1b/bin/openswarm#L6809-L6850)、[実行時間上限と進行中の予約](https://github.com/surlymochan/swrm/blob/4f63d5b3579966b2428afd5b03a99fd448c83e1b/bin/openswarm#L4582-L4626)。[合成試験の条件](https://github.com/surlymochan/swrm/blob/4f63d5b3579966b2428afd5b03a99fd448c83e1b/tests/test_route.py#L53-L129)。 | 実行時間を日次で上限制御する例です。週次の公式割合と実行時間は別単位です。別系列を優先する順序だけでは、同じ変更の作成側を除く証拠になりません。 |
| nikeru8/quota-router · [MIT](https://github.com/nikeru8/quota-router/blob/cfeb0efff64a00214841fb1835cfe9f2dcd2a4da/LICENSE) | [同系列のアカウント選択と対象外の内蔵子作業](https://github.com/nikeru8/quota-router/blob/cfeb0efff64a00214841fb1835cfe9f2dcd2a4da/README.md#L5-L23)、[短期枠の残量予測](https://github.com/nikeru8/quota-router/blob/cfeb0efff64a00214841fb1835cfe9f2dcd2a4da/quota_router/core.py#L2473-L2499)、[ロック内での実行中と予約の再集計](https://github.com/nikeru8/quota-router/blob/cfeb0efff64a00214841fb1835cfe9f2dcd2a4da/quota_router/core.py#L2612-L2630)。 | 二重計上の反例に使えます。同系列のアカウント分配は今回の配役・権限モデルに組み込みません。起動後の子作業がホストの予約を通るか別に照合します。 |
| tokensleft/tokensleft · [MIT](https://github.com/tokensleft/tokensleft/blob/c8d9987c9c7eb9c1a49568a2b53e38ab8801239d/LICENSE) | [期間消化率・枯渇予測・観測した到達時刻](https://github.com/tokensleft/tokensleft/blob/c8d9987c9c7eb9c1a49568a2b53e38ab8801239d/lib/forecast.js#L15-L119)、[上流試験](https://github.com/tokensleft/tokensleft/blob/c8d9987c9c7eb9c1a49568a2b53e38ab8801239d/test/forecast.test.js#L13-L143)。 | 予測と事実を分ける対照です。期間平均の外挿であり、未反映の予約や利用者指定の配分は入力にありません。 |

## 固定ソースを実行して比較したこと

Node.js v24.24.0 の権限制限下で、公開ソースの計算部分だけをメモリ上で実行しました。提供元に問い合わせず、ログイン情報・ユーザー設定・本体の実データは入力していません。

1. **Orca Usage Governor**　上記固定版の [evaluatePool](https://github.com/mculp/orca-usage-governor/blob/a9d47392f4f7bebcc00f813c7dccef2a911bd734/src/core/quotas.mjs#L160-L270) を含む `quotas.mjs` と、依存先の [冷却処理だけ](https://github.com/mculp/orca-usage-governor/blob/a9d47392f4f7bebcc00f813c7dccef2a911bd734/src/core/cooldowns.mjs#L103-L123) を組み合わせました。冷却中の対象は空です。基準時刻は2026年12月24日00時UTC。通常の短期枠は30%使用・回復まで4.8時間、週次は回復まで3日です。以下は独自の合成入力です。

| 条件 | 実出力 | 設計上の差 |
| --- | --- | --- |
| Claude・Codex週次65%使用 | 両方候補。Claudeは残35%、並列目安4 | 短期残70から余裕10を引き、1件15で見積もる計算です。UNHARNESSの「35−未反映7−保護10、各3で6件確保」と入力・単位が違い、目安4を予約4件にはできません。 |
| 両方の週次95%使用 | 両方対象外 | 提供元の拒否・本人指定と、独自の余裕率を分けます。 |
| 短期値あり、両方の週次値なし | Claude対象外、従量超過未設定のCodexは候補 | 欠測の扱いは経路ごとに異なります。残量不明で拘束枠を保証できない操作だけ保留します。 |
| AGの短期40%使用、Gemini週次65%・3p週次96%使用 | Geminiだけ候補 | 全モデル一括停止と異なるグループ間の枠転用を防ぎます。 |
| 端末AでClaude利用量の取得制限、端末Bで1分前の週次残53%を取得。契約識別値が一致 | Aで残53%を採用 | 取得制限を残量ゼロと区別します。予約の所有や権限は移しません。 |
| 上と同条件で識別値が不一致 | Aの残量は不明のまま、対象外 | 別契約を誤って加算しません。上の2例は同じプロセス内の端末データで、物理端末間の通信試験は未実施です。 |

2. **Orcaの品質補正**　[applyRoutingMultipliers](https://github.com/mculp/orca-usage-governor/blob/a9d47392f4f7bebcc00f813c7dccef2a911bd734/src/core/scorecard.mjs#L692-L715) と同ファイルの丸め・中央値関数を使用しました。最小5件、重み0.25の合成条件で、4件・評価100は標本不足で倍率1、10件・評価90は1.15、10件・評価60は0.85でした。数値は倍率検証用です。ベンチマークに落ちたモデルを他の成功歴だけで復帰させる判断には使いません。
3. **TokensLeft**　`lib/forecast.js` を直接参照するようモジュールの読込先だけを置換し、`test/forecast.test.js` の上流9試験が全て通過しました。開始直後の外挿抑制、初回取得時点で既に上限に達していた場合と、途中で到達を観測した場合の区別を含みます。

## 次の接続試験

- F-022・F-025で、同一契約・枠・期間の異なる端末の観測が食い違う時は取得時刻、対象モデル、共通枠、未反映予約の対応を確認します。新しく届いた側が同じ消費を含むか分からなければ、予約を解除しません。
- F-036・F-037で、標本数、対象の難度、推論設定とモデル世代を揃えます。実績悪化は同条件の再試験を促し、正解と独立性の照合を省略しません。同じ条件に見えている別名モデルの入替えも再試験の対象です。
- T3の承認済み読取経路を先に照合します。複数の常駐収集器を重ねた場合の認証、ポーリング回数、端末間同期、更新保守の増分を回避します。移植を再検討するのは標準接続で取れない必須項目が確認された場合です。
