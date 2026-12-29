# 配布物と作業記録の照合

検査対象の Pack を再作成して照合する方式と、署名された工程間の受け渡しを照合する方式を比較します。試験用の鍵、入力、作業ディレクトリは実行時に用意します。利用者の署名鍵や実際の配布物を渡す必要はありません。

[依存の固定値](wheels.txt)は **Windows x64・CPython 3.13 用** です。他の環境では同じ版でもホイールが異なることがあります。ハッシュが一致しない場合は、その入力でのインストールを止めて配布物と実行環境を照合します。

ソース外に用意した、この試験専用の仮想環境で次を実行します。

```powershell
python -m pip --isolated install --require-hashes --only-binary=:all: --no-deps -r experiments/provenance/wheels.txt
python -B -m unittest discover -s experiments/provenance -p test_compare.py
python -B experiments/provenance/compare.py
```

一方の方式だけで見逃し得る条件を確認します。例えば、過去の一式を再提出すると、内部の署名関係が成立していても対象版とは一致しないことがあります。逆に、配布物の内容だけを照合しても、正しい担当が各工程の記録に署名したかは判定できません。
