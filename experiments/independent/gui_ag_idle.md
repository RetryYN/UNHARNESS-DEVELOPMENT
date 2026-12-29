# 待機中の通知と停止時の受領

AG の通知が画面に出るまでと、依頼が受領されるまでを別々に観測します。ホストが送信を終えても、同じ会話が応答したことは確定しません。

[gui_ag_idle.py](gui_ag_idle.py) · [gui_ag_hook.py](gui_ag_hook.py) · [gui_ag_inbox.py](gui_ag_inbox.py)

## 試験手順

1. 閉じた受信箱と、対象が結び付いた待機中の受信箱を用意します。終了イベント、通知監視、タイムアウト後の遅い応答を別の順で発生させます。
2. 送信直前に追加入力、会話の切替、失効を差し込みます。停止と監視が同時に通知を見つける場合も含めます。
3. 応答なし、ほかの分岐・モデルからの応答、正しい応答を一件ずつ再照会します。

リポジトリのルートから実行します。

~~~sh
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_ag_idle.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_ag_hook.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_ag_inbox.py'
~~~

## 判定

コマンド終了、画面表示、応答完了の三つを別に数えます。同じ機会に二度送らず、宛先と内容が一致した完了応答だけを受領にします。応答が遅れた場合は再送せず観測を続けます。

[印を使う待受](gui_issue_watch.md)を含め、ここで試すのは一時環境の状態遷移です。端末への入力、フックの設置、会話の起動は行いません。
