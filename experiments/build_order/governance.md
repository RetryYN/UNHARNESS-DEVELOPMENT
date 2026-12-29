# 査読の独立性とモデルの順位を分ける

モデルの評価順位を使う条件と、変更の作成に関与した系列を除外する条件は、異なる失敗を防ぎます。候補選定と結果の受け入れを同じ組み合わせで比べます。

## 確かめ方

作成者と査読者を入れ替えて組み合わせを列挙し、順位を比較する場合と省く場合の差を確認します。次に共同作成・作成者の誤申告・撤回・別版の結果を与えます。

リポジトリのルートから実行します。

~~~sh
node experiments/build_order/governance_probe.mjs
node --test experiments/build_order/governance.test.mjs experiments/build_order/governance_probe.test.mjs
~~~

## 読み取る結果

順位の条件を外した場合に変化する組と、同じ作成系列が通ってしまう組を別々に数えます。申告だけに基づく系列、査読の取り消し、判定対象の版の違いは受領側の記録と照合します。

比較は合成候補に対するものです。実際の担当の適性、利用者の選好、査読の有効性を自動で決めません。

[governance_probe.mjs](governance_probe.mjs) · [governance.json](cases/governance.json)
