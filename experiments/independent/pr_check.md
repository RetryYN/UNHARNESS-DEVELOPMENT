# PR を判定する実験

動作確認には架空の Git リポジトリと[試験専用の CI 定義](fixtures/design_workflow.yml)を使います。公開先の CI とは独立しています。手元の試験には GitHub へのログインや外部 API の呼び出しは必要ありません。

## 判定の決まり

対象の版、基準版、合流後のツリー、必要な検査とその実行環境を照合します。変更前の判定をそのまま流用せず、試験の削除を合格扱いしません。作成系列と独立判定を区別します。検査の合格、合流の判断、合流の実行は別の操作です。

## CIと手元

[照合器](ci_coverage.py) が受け付ける定義は [試験用の合成ワークフロー](fixtures/design_workflow.yml) だけです。実際の PR を照会しても、このリポジトリの GitHub Actions の成功を照合できません。対象コミットと実行結果は GitHub で別途確認し、この実験の出力を合流許可に使わないでください。

ホストの成功だけから、別の環境や別の対象版での合格を推定しません。照合用の CI 定義と対象の版が一致しない場合、実行記録が利用できないことを返します。手元で検証した範囲と不足は別々に扱います。

対象のコミットを確認してから、その版の最新の試行を選びます。別の版だと確認できた記録は今回の成否に影響しません。版を特定できない記録が混ざっていれば保留します。

同じ最新試行の記録が複数届いたときは、全ステップを含む記録全体を照合します。項目の並びが違うだけなら同じ記録です。整数の `1`、小数の `1.0`、真偽値の `true` は区別し、食い違いがあれば受信順にかかわらず保留します。

## 読めない記録

対象、試行番号、有効な環境や実行記録を確定できない場合は、判定に必要な項目が未確認のまま残ります。該当する原本を再取得して照合します。実運用の記録やホストのアクセス権は同梱していません。

親 PR がある場合、`parent` には自分以外の PR を指す正の整数を指定します。親がなければ項目を省くか `null` を指定します。配列や文字列などが届いた場合はその値を依存関係の検索に使わず、該当する PR に確認理由を表示します。ほかの PR の判定は続きます。

```sh
python3 -B -m unittest discover -s experiments/independent -p 'test_pr_check.py'
python3 -B -m unittest discover -s experiments/independent -p 'test_pr_order.py'
python3 -B -m unittest discover -s experiments/independent -p 'test_pr_assign.py'
python3 -B -m unittest discover -s experiments/evidence -p 'test_collect.py'
```
