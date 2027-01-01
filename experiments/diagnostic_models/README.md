# 同じ損失を生む原因を切り分ける

[診断の設計](../../docs/design/diagnosis.md) に沿って、送信側の回線と受信側の処理能力を変えた4通りの予測を、手計算した合成の観測値と照合します。実行には Python 標準ライブラリと同梱の [シミュレータ](../../modules/design_cycle/flow.py) を使います。リポジトリ直下で実行してください。

```sh
python3 -B experiments/diagnostic_models/flow_diagnosis.py
python3 -B experiments/diagnostic_models/evidence.py
python3 -B -m unittest discover -s experiments/diagnostic_models -p 'test_*.py'
```

出力の `diagnoses.aggregate` では、合計だけを見ると回線・受信側・両方の3候補が残ります。`next` は候補を区別できる最初の観測項目です。送信側で損失を観測した `sender_loss` でも2候補が残り、回線だけを増強した別試験が必要になります。未観測の `null` と損失ゼロは区別します。

`changes` は条件を変えた予測です。`rollback` は設定を戻して空のキューからやり直します。`section_coverage` は観測された差をモデルが表現できるかを調べます。値や増減方向の一致は別に照合します。

`evidence.py` は同じ合成例の出力を現行の機能定義（`F-032〜035` / `UH-32〜35` / `AT-41〜44`）ごとに分け、対象・版・入力・観測・未確認範囲・由来（旧 `F-017 / AT-22`）・未実行操作を記録します。自己申告の印やハッシュの束は使わず、評価のたびに `flow_diagnosis.report()` を再実行し、手計算した合成 6 秒キュー例の完全な参照期待値および正規レコード全体と厳密型一致（`type(a) is type(b)`、キー欠落・余分・1 数値改変も不一致）で照合します。

- 版の取得時は `GIT_*` 環境変数を除去し、対象コード 4 ファイルと機能定義 4 ファイルの実バイト列を `git show HEAD:<path>` と比較します。1 ファイルでも未コミット差分があれば `uncommitted_changes` で保留とし、`version` は `dirty-<hash>` とします。`.git` が無い展開先では `code_bundle` として動作します。
- 機能定義の `uh` / `f` / `at` / `title` / `action`・`expect` の SHA-256 は固定定数 `REVIEWED_SPECS` と照合し、改変や破損 JSON は例外を投げず `spec_alignment_mismatch` で保留とします。

判定結果は2段階に分けて返します。

- `synthetic_scope_status`: 合成 6 秒キュー例の範囲で、再実行結果・参照期待値・機能定義照合・未コミット変更なし・記録全体の厳密一致をすべて満たせば `pass`、1 か所でも不一致があれば `hold`。
- `acceptance_status`（および `status`）: `AT-41〜44` 受入条件全体に対する判定。`unexecuted_at_actions` が残る限り `hold` です。操作の実施記録に応じて未実行一覧を消し込み保留を解く仕組みは、本課題の範囲外の残作業（別課題／親課題 #12）です。

CLI 出力は ASCII エスケープ JSON（`ensure_ascii=True, allow_nan=False`）とし、出力先の文字コード（`cp1252` / `ascii` 等）に依存しません。