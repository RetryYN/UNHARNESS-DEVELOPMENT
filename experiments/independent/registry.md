# 試験の登録、選択、実際の開始を突き合わせる

登録元、検査を選択する処理、実際に起動した検査を別々に取得します。一つの一覧から全てを生成すると、共通の漏れを検出できません。

[check_registry.py](check_registry.py) · [cms.py](cms.py) · [cms_registry.py](cms_registry.py) · [coverage.md](coverage.md)

## 試験手順

- 登録元から期待集合を作ります。実行側でモジュール・クラス・検査名と親子関係を観測します。件数が同じ別の ID、重複、両側での共通の漏れを1件ずつ入れます。
- 実行版、ジョブ、試行、実行環境を分離し、再利用、スキップ、途中終了、未着を新しい成功と区別します。
- 表示が省略された行は前後の一意な位置と親子関係を確かめます。候補が複数なら仮の名前で補わず欠測とします。

リポジトリのルートから実行します。

~~~sh
python3 -B -m unittest discover -s experiments/independent/ -p 'test_check_registry.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_ci_coverage.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_cms.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_cms_position.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_cms_registry.py'
python3 -B experiments/independent/cms.py
node --test experiments/independent/cms_registry.test.mjs
~~~

## 判定

対象版の必須集合から欠落した ID、余分な ID、重複を別に出します。別の版や無効な試行が成功しても不足分を補えません。

[比較手順](../probes.md)の合成入力では外部のリポジトリや CI への接続は不要です。実際の案件の網羅性は、その登録元と起動証拠から改めて判断します。
