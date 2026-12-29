# INSIGHTを使った画面・処理枠・バッチ時刻の比較

[接続の判断](../../experiments/independent/insight.md)と[受領の集計](attribution.mjs)を確認し、模擬した負荷を使って配分案を比較します。

[通知が1秒遅れたときの検証](../../experiments/independent/stability.md)に、既存5秒周期と[最初の書き込みからまとめて処理する試案](rolling.mjs)の比較を記録しました。試案は `planner.replay(day, plan, {drain: rollingDrain(3)})` として再生ごとに新しい関数を渡します。1回の再生中は処理枠の履歴を保持します。既定の候補や時刻を変えず、時刻切替の `schedule` との併用はできません。

[処理量による動的切替と過負荷の比較](../../experiments/independent/adaptive.md)は、[adaptive.mjs](adaptive.mjs)の `adaptive` を読み込み、再生ごとに `planner.replay(day, plan, adaptive())` で試せます。既定の比較は応答優先で、`{mode:'batchOnly'}` は受付順を保ち待ち時間だけを変更、`{eco:true}` は軽負荷で長めに待機、`{mode:'deferRefresh'}` は独立した再読込も延期する試案です。条件を変えて比べる際は `adaptive({capacity:42})` などと明示します。再生側の `horizon` だけを延ばせば元の締切 `deadline` を変えずに残りを追えます。処理枠の履歴を波ごとに作り直さないでください。

[画面・全件終了・未完了とCPUの同時比較](../../experiments/independent/balance.md)には [balance.mjs](balance.mjs) の `balance({shared:true})` を再生ごとに渡します。変動時は受付を分割しません。共通資源を使える場合だけ、前の秒のDB待ちから配分を調整します。専用資源の場合は `shared:false` のままです。`profile` は事前に判明した仕事の種類で指定します。実績に合わせて最良の値を後付けしません。

標準の工程計画とは独立した任意のモジュールです。Node.js 24 の標準機能だけで動きます。外部への送信、画面の切替、処理枠の変更、バッチの予約は行いません。

## 同じ作業を複数案で試す

リポジトリ直下で実行します。例では閲覧と返信の小さな合成履歴で案を選び、別の時刻に来た返信で再生します。

~~~sh
node --test modules/insight/*.test.mjs
node --input-type=module <<'JS'
import {createPlanner, predict} from './modules/insight/joint.mjs'
import rows from './modules/insight/geometry.example.json' with {type:'json'}
const planner = createPlanner(rows)
const day = (context, t) => ({context, tasks: [
  {t, device:'narrow', target:'R-04', reply:context==='reply'}
]})
const model = planner.train([day('monitor', 2), day('reply', 9)])
console.log(predict(model, 'reply').methods.joint)
console.log(planner.evaluate(model, [day('reply', 12)]).all.methods)
JS
~~~

[画面寸法の例](geometry.example.json)は画面と端末の組み合わせを比較する例です。別案件では `createPlanner(rows)` に許可された入力を渡します。各行は画面名 `view`、端末名 `device`、対象別の縦位置 `y`（px）、開く時の読取列 `open`、送信時の操作列 `send`（読取と書込1回）を持ちます。先頭の画面を固定案とします。画面自体やブラウザは不要です。

- `train` の入力は閲覧案内 `monitor` と返信依頼 `reply` の両方を含む履歴です。1区間120秒、操作意図の発生秒 `t` は0〜119、対象 `target` は縦位置のキーです。通知ごとに20秒周期の到着分布を求めます。履歴不足や全件完了できる共通案がない場合は `null`、未知の通知に対する予測は共通案です。
- `evaluate` は別の区間で固定案 `fixed`、共通案 `shared`、通知別の同時選定案 `joint` 等を比較します。拒否と未完了の合計 `bad` を先に確認し、完了者の画面応答 `front` と後処理を含む `end`（各区間の95パーセンタイルの平均秒）、最大残件 `stock` を見ます。訓練・調整・評価の区間は呼出元で分けます。いずれも入力は0〜119秒です。単独の `replay` は遅延を試すため0〜179秒の入力も受け取ります。
- 画面探索は縦150pxごとに1秒、通信とDBは合計36処理枠、バッチは5・10・20秒周期で開始秒をずらし、120秒後に残件を60秒観測する仮説です。第3引数 `'neutral'` で探索時間を除き、`'shift'` で到着を5秒遅らせて結論の変化を調べられます。実測の速さ・最適時刻を保証しません。

## 必要な分析だけ使う

| 入口 | 入力と判断 |
| --- | --- |
| [signals.mjs](signals.mjs) | `summarize` は試行の開始、誤操作、完了、取消を画面版・作業・端末ごとに集計します。`selectors` は条件照合、行動分析、本人の好みから選び、許された候補のIDと根拠を返します。[入力例](signals.test.mjs) |
| [load.mjs](load.mjs) | `simulate` は発生秒、読取・書込の種別、操作キーを持つ要求列と容量・周期から通信待ち、DB待ち、残件、拒否を秒別に返します。[検証例](load.test.mjs) |
| [attribution.mjs](attribution.mjs) | `summarize` は群割付と全員の初回操作秒を照合します。`diagnose` は事前予測と同日の対照群の差、施策群と対照群の差を別々に評価します。無作為割付と群間の分離を確認できない場合、欠測、計画日数未達、32日未満、判定境界にかかる場合は判断を保留します。[判定例](attribution.test.mjs) |

## 設計と実測に戻す

設計時は画面・容量・時刻の候補、仮定、棄却した案と理由を残します。予測が外れた条件は次の試験に加えます。検証時は画面の版を固定し、初回操作、完了時刻、DBの残件と拒否を別に計測します。施策の効果が疑われる場合は、同時期の対照群との比較を残し、施策後の観測だけで元の予測を更新しません。合成入力の改善は配備判断に使いません。
