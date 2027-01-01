# 同じ損失を生む原因を切り分ける

[診断の設計](../../docs/design/diagnosis.md) に沿って、送信側の回線と受信側の処理能力を変えた4通りの予測を、手計算した合成の観測値と照合します。実行には Python 標準ライブラリと同梱の [シミュレータ](../../modules/design_cycle/flow.py) を使います。リポジトリ直下で実行してください。

```sh
python3 -B experiments/diagnostic_models/flow_diagnosis.py
python3 -B -m unittest discover -s experiments/diagnostic_models -p 'test_*.py'
```

出力の `diagnoses.aggregate` では、合計だけを見ると回線・受信側・両方の3候補が残ります。`next` は候補を区別できる最初の観測項目です。送信側で損失を観測した `sender_loss` でも2候補が残り、回線だけを増強した別試験が必要になります。未観測の `null` と損失ゼロは区別します。

`changes` は条件を変えた予測です。`rollback` は設定を戻して空のキューからやり直します。`section_coverage` は観測された差をモデルが表現できるかを調べます。値や増減方向の一致は別に照合します。

## 現行の対応範囲（合成例）

本ディレクトリは旧 F-017 / AT-22 の資料に由来する合成例であり、**受入試験の合格実績ではありません**。「条件不足・未実行は保留する」は、自動の合否判定コードを作らないことで満たします。

| 出力 | 現行対応 | 入力 | 観測したこと | 未実行の操作 |
| --- | --- | --- | --- | --- |
| `predictions` | UH-32 / F-032 / AT-41 | 合成の需要 `[2, 2, 2, 2, 0, 0]` MB/秒、バッファ 2 MB、回線・受信能力 4 組 | 固定順の 6 秒シミュレーションのタイムライン・区間別廃棄量・回線増強時の廃棄予測 | 通知順の非開示・変更比較、実測到着時刻との突合、誤差 20% 集計、供給欠測時の容量境界 |
| `diagnoses`・`section_coverage` | UH-33 / F-033 / AT-42 | 手計算の合成観測 4 例（`control`・`aggregate`・`sender_loss`・`receiver_loss`） | 合計だけでは 3 候補が残ること、区間廃棄で候補が絞られること、欠測とゼロの区別、`section_coverage` が `represented` であること | 実障害・外部公開事例との照合、旧版遅着、上流遮断中の下流観測、隔離先での実復旧 |
| `changes` | UH-34 / F-034 / AT-43 | `healthy`・`link`・`receiver`・`both` の 4 条件に対する単独変更・組合せ・`rollback` 予測 | `both` で回線のみ増強すると廃棄 2 MB と最大滞留 2 MB が送信側から受信側へ移ること、両方増強で 0 MB、空キュー再実行の `rollback` で 2 MB に戻ること | 隔離先での実測、実機復旧時間の計測、重複した待ちの分離、PR 合流間隔の突合 |
| `test_flow_diagnosis.py`・`test_diagnosis.py` | UH-35 / F-035 / AT-44 | 上記合成出力と欠測・矛盾・順序入替の最小ケース | 出力の回帰、欠測時の `hold:missing`、矛盾時の `hold:unmodeled`、順序入替での候補消滅、および本文書と機能定義の番号照合 | 判定条件を 1 つ欠いた変異版との比較、独立観測票の分離、未見例・外部事例の評価 |
