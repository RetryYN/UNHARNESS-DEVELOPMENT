# 判定と実行の循環依存を切る

判定、操作の実行、CLIの入口を小さな合成部品に分け、交換順で相互参照がなくなるかを調べます。呼び出し側を維持して判定部分だけを分離する案を、入口や依存先を一緒に変える案と比較できます。

## 確かめ方

依存グラフを先に確認し、読み込み可能な候補に同じ判定例を渡します。現行と同じ合流可否が返るか、参照の輪が残っていないか、入口の変更が要るかを別々に記録します。

リポジトリのルートから実行します。

~~~sh
node experiments/build_order/cycle_probe.mjs
node --test experiments/build_order/cycle.test.mjs experiments/build_order/cycle_probe.test.mjs
~~~

## 読み取る結果

依存の輪がなくなっても、未解決の指摘を無視したり失敗時に実行へ進んだりすれば候補から外します。読み込み不能も独立に記録し、判定の一致には数えません。

同梱の試験は[合成した3部品](fixtures/merge_gate/)を使います。別のコードでの型検査や呼び出し元の互換性は個別に確認します。

[cycle_variants.mjs](cycle_variants.mjs) · [cycle_probe.mjs](cycle_probe.mjs) · [cycle_probe.test.mjs](cycle_probe.test.mjs)
