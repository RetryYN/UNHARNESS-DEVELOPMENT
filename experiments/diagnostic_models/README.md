# 同じ損失を生む原因を切り分ける

[診断の設計](../../docs/design/diagnosis.md) に沿って、送信側の回線と受信側の処理能力を変えた4通りの予測を、手計算した合成の観測値と照合します。実行には Python 標準ライブラリと同梱の [シミュレータ](../../modules/design_cycle/flow.py) を使います。リポジトリ直下で実行してください。

```sh
python3 -B experiments/diagnostic_models/flow_diagnosis.py
python3 -B experiments/diagnostic_models/evidence.py
python3 -B -m unittest discover -s experiments/diagnostic_models -p 'test_*.py'
```

出力の `diagnoses.aggregate` では、合計だけを見ると回線・受信側・両方の3候補が残ります。`next` は候補を区別できる最初の観測項目です。送信側で損失を観測した `sender_loss` でも2候補が残り、回線だけを増強した別試験が必要になります。未観測の `null` と損失ゼロは区別します。

`changes` は条件を変えた予測です。`rollback` は設定を戻して空のキューからやり直します。`section_coverage` は観測された差をモデルが表現できるかを調べます。値や増減方向の一致は別に照合します。

`evidence.py` は同じ合成例の出力を現行の機能定義（`F-032〜035` / `UH-32〜35` / `AT-41〜44`）ごとに分け、対象・版（既定は `git rev-parse HEAD`、取得不可時は `code_sha256` 束 ID）・入力・観測・未確認範囲・由来（旧 `F-017 / AT-22`）・実行バインディング（`execution_binding`: 対象コード4ファイル、機能定義 JSON、入力、観測、全体の SHA-256）を記録します。自己申告の印だけでは合格にせず、コード・機能定義からの再ハッシュ照合と、独立期待値による値レベルの検算（予測時系列・保存則、診断候補と区間被覆、改善比較と負担移動、`F-035` 各例の `input`/`expected`/`actual`/`passed`）を行います。

判定結果は2段階に分けて返します。

- `synthetic_scope_status`: 合成 6 秒キュー例の範囲で、実行バインディング・仕様一致・値レベル検算・必須記録を満たせば `pass`、不備や改ざんがあれば `hold`。
- `acceptance_status`（および `status`）: `AT-41〜44` 受入条件全体に対する判定。`cases[0].action` に未実行操作（`unexecuted_at_actions`）が残る限り `hold`（理由に `unexecuted_at_actions` を含む）。

旧 ID のみや ID 付け替えだけの変換、予測のみでの代用、仕様不一致、偽の版、条件不足、壊れた型、未実行はすべて `hold` にします。CLI 出力は ASCII エスケープ JSON（`ensure_ascii=True`）とし、出力先の文字コード（`cp1252` / `ascii` 等）に依存しません。
