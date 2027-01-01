# ローカルで開発を続ける

最初の検証ではPython 3.12以降、Node.js 24、Gitを使います。リポジトリのルートで以下を実行します。Windowsでは python3 を python に読み替えます。試験を追加で動かすときは[環境と制約](TESTING.md)を確認してください。

~~~sh
python3 -B tools/process_plan.py docs/design/examples/local.json --json
python3 -B tools/requirement_order.py --focus F-007 --order build
python3 -B tools/check_vmodel_docs.py
python3 -B -m unittest discover -s unharness -p 'test_placement.py'
node --test unharness/review.test.ts
~~~

## 作業を引き継いだら

1. [設計の入口](docs/design/README.md)と[残る課題](DEVELOPMENT.md)で、対象の機能、受入条件、再現に使う試験、まだ観測できていない条件を確認します。
2. 既存のブランチや作業ツリーに未完の編集がないか確認します。[整理の候補を調べる処理](tools/worktree_triage.py)は読み取り専用です。対象版の一致と、残すべき差分や証拠を照合します。
3. [既存部品を使う例](docs/oss/chimera.md)に沿って、手元で動かせる最小の反例を選びます。対象の修正後に、関係する利用側と[回帰試験](TESTING.md)を確認します。
4. [引き継ぎの観測項目](docs/design/handoff.md)を使い、試験した版、実際の起動、完了、未確認の範囲を区別して残します。

## GitHubや実際の会話を使わずに試す

~~~sh
python3 -B tools/issue_intake.py docs/design/examples/ordering.json --snapshot docs/design/examples/ordering.json
python3 -B -m unittest discover -s tools -p test_development_gui.py -k test_loop_reads_confirmed_receipts
node --test experiments/independent/pr_replay.test.ts
node --test uncode/*.test.mjs
~~~

最初のコマンドは架空の変更の一覧を読みます。実行時のGit履歴や判定の入力が不足する場合にその操作を保留できることも確認します。2つ目は受領から次工程への進行を1件で試します。同じファイルの全件は Windows では長時間かかることがあります。3つ目は独立した査読担当、対象版、検査が足りない場合と正常な場合を比べます。最後は[UNCODE](uncode/README.md)の専用試験です。

## 実行環境ごとに補う検査

| 条件 | 準備 | 調べる結果 |
| --- | --- | --- |
| 単一端末 | [ローカル受理先](unharness/RUNTIME.md)と合成入力 | 同じ操作をCLIとMCPから依頼したときの起動と受領の数 |
| 複数の画面 | [GUI連携](docs/governance/development.md)と模擬した担当 | 画面を閉じた後の再通知、受け手の着手、回答の重複防止 |
| 切断と再開 | [通信試験](experiments/independent/protocol.md)と別のプロセス | 応答を失った処理が残るか、再照会で同じ受付を取得できるか |
| 複数端末 | [担当移管の試験](experiments/independent/transfer.md) | 旧担当の復帰、失効、未使用予約の返却先、実測がない時間帯 |
| 負荷 | [継続負荷の条件](experiments/independent/machine_soak.md) | 起動時間、台帳の待ち、画面応答、失効処理の遅れ |

比較には一時的な台帳と合成入力を使用します。通常利用中の会話にフックを設定したり、外部の実行先に接続したりする必要はありません。作業先を固定する[追加試験](experiments/local.py)では先にGitの状態と対応する環境を確認します。
