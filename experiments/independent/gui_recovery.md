# 後任も失効したときの再開

最初の担当から引き継いだ後に、後任の接続も失われる場合を試します。未読と既読は担当が応答できることの証拠にはなりません。

[test_gui_recovery.py](test_gui_recovery.py) · [gui_checkpoint.py](gui_checkpoint.py) · [gui_issue_exchange.md](gui_issue_exchange.md)

## 試験手順

既読・未読の2条件に、引継ぎ先だけが失効する、双方が失効する、失効前に結果が受領される、の3条件を掛け合わせます。各例で、未処理の通知、受領済みの結果、担当世代、残った予約を再起動後に取得します。

リポジトリのルートから実行します。

~~~sh
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_recovery.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_handoff.py'
~~~

## 判定

受領済みなら同じ結果を再照会します。未受領で担当がいなければ、依頼と未確定の消費を保ったまま新しい委任を待ちます。古い担当の遅着で未読や現行の担当を消さないようにします。

次の会話では対象、版、未処理分を再照会します。開いた画面、待受の生存、作業を再開できる権限はそれぞれ独立に判定します。
