# 一回限りの合図で変更を取りに行く

ホストは変更を正本に記録し、待受中の相手に確認の合図だけを渡します。合図に本文、作業権限、認証情報を含めません。

[gui_issue_watch.py](gui_issue_watch.py) · [gui_issue_feed.py](gui_issue_feed.py) · [test_gui_issue.py](test_gui_issue.py) · [unharness/issue_feed.py](../../unharness/issue_feed.py)

## 試験手順

1. 一時フォルダで、待受開始前・待受中・期限後に印を置く条件を作ります。
2. 同じ機会に印が重なった場合と、読み取ってから次の待受を作るまでに変更が届いた場合を分けます。
3. 印を見つけたら対象と版を正本で確認します。再び待つ場合は別の識別子で新しい待受を用意します。

リポジトリのルートから実行します。

~~~sh
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_issue.py'
~~~

## 判定

正常な印の `UH-CHECK`、期限切れの `UH-TIMEOUT`、起動不能の `UH-UNAVAILABLE` を区別します。書込み成功やタイムアウトだけでは受領になりません。閉じた待受に印を置き直しても二度目の通知を送りません。

待受に空白があっても、[変更の再読](gui_issue_exchange.md)で未処理分を回収します。試験では外部サービスを使いません。
