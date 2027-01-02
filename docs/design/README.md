# 設計の読み方と更新

[機能一覧](index.md)では、調査、機能、受入条件、運用試験を同じ行からたどれます。[開発計画](../../ROADMAP.md)には定義を固める順と実装する順を別々に記録しています。機能を追加・移動したら、[段階別の機能表](../../ROADMAP.md#再編した機能を試す順序)でも主な検証先に一度だけ載せ、直接の依存先を先に置きます。

`python3 -B tools/requirement_order.py --phase 1` で表全体の対応を検査し、段階1の機能を確認できます。

## 機能を変更する

1. [機能定義](features/)で対象の F 番号を開きます。`requirement` が期待する動作、`design` が設計案、`cases` が受入条件です。発見事項の `source` や設計文中の Markdown リンクは、出力先の `docs/vmodel/` を基準に書きます。
2. 先に反例と観測方法を決めます。例えば、依頼を再送して同じ ID が返っても、実際に起動した処理が二つなら重複実行です。受付の応答と起動記録をそれぞれ照合します。
3. リポジトリのルートで次のコマンドを実行し、差分と対応するテストを確認します。`--write` が更新するのは設計の表や索引です。配備や承認は行いません。

```sh
python3 -B tools/check_vmodel_docs.py --feature F-007
python3 -B tools/check_vmodel_docs.py --write
python3 -B tools/check_vmodel_docs.py
git diff -- docs REQUIREMENTS.md ACCEPTANCE.md
```

[要件表](../../REQUIREMENTS.md)、[受入表](../../ACCEPTANCE.md)、[互換用の一覧](changes.json)、[機能一覧](index.md)、[対応記録](../vmodel/traceability.yaml)の 5 ファイルに加え、差分がある場合は `docs/vmodel/` 内の表・逆引き列（`L1-requirements.md`・`L2-screen-list.md`・`L3-functional-requirements.md`・`L4-function.md`・`L9-system-test-design.md`・`L11-trace-uat.md`・`L12-acceptance-test-design.md`・`L14-operational-test-design.md`・`research.md` の `<!-- generated:feature-findings -->` ブロック）も機能定義から更新します。文書の対応関係がそろっても、実装が要件を満たしたとは限りません。

## 外した場合の影響を調べる

```sh
python3 -B tools/check_vmodel_docs.py --without F-007
python3 -B tools/requirement_order.py --focus F-007 --order build
```

前者は削除の影響を表示する予行です。後者は関連項目を実装順に表示します。いずれもファイルは削除しません。

## 調査と設計の深さを変える基準

変更が引き起こす失敗と、元に戻す難しさから検証範囲を選びます。表示文言だけの変更と、契約や権限をまたぐ変更では、必要な反例も異なります。[合成入力](examples/local.json)で工程を確認できます。

## コマンドと証拠の扱い

```sh
python3 -B tools/process_plan.py docs/design/examples/local.json --json
python3 -B tools/check_vmodel_docs.py --packet AT-07
```

試験に使った入力、対象版、実行結果、未確認点を分けて記録します。公開用の例には架空の入力を使います。調査記録については[出所と限界](references.md)も確認してください。

## 変更ごとの参考資料

- 新しい依頼では[受付](issue-intake.md)、[工程](process.md)、[引継ぎ](handoff.md)、[完了と取消](lifecycle.md)を照合します。
- 判断が難しいときは[問題の診断](diagnosis.md)、[一般化の境界](generalization.md)、[調査と反証](research.md)、[根拠の評価](research-quality.md)を使います。
- 部品の検討では[適用範囲](adoption-scope.md)、[比較試験](component-trials.md)、[採否](component-selection.md)、[指揮方式の比較](../oss/orchestration.md)を参照してください。
- 外部への提供や連携については[提供形態](service-delivery.md)、[外部部品](vendor-oss.md)、[UNCODE の設計](../uncode/implementation.md)を確認します。
