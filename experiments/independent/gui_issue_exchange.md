# 3者間の通知と作業中の変更

3人の参加者に対して、送信元と宛先が異なる6方向を作ります。通知で気付いた時刻、変更を読んだ時刻、返答を受領した時刻を分けます。

[gui_issue_feed.py](gui_issue_feed.py) · [gui_checkpoint.py](gui_checkpoint.py) · [gui_notify.py](gui_notify.py) · [gui_lane.py](gui_lane.py) · [unharness/issue_feed.py](../../unharness/issue_feed.py)

## 試験手順

| 場面 | 差し込む操作 | 確認点 |
| --- | --- | --- |
| 待受の前 | 同じ変更を続けて通知 | 未読を保持し、同じ変更で二重に起こさない |
| 処理の途中 | 次の変更を通知してから、古い処理を完了 | 新しい未読は残る |
| 交代中 | 前任の変更を遅らせ、後任の応答を先に届ける | 前任の結果で後任を完了にしない |
| 範囲縮小 | 提出後、受領前に条件を変更 | 当初の条件で受理しない。無関係な仕事は継続できる |
| 再開 | 読取直後に再起動し旧トークンで完了を試みる | 交代後の待受を旧トークンで閉じない |

リポジトリのルートから実行します。

~~~sh
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_lane.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_checkpoint.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_notify.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_handoff.py'
~~~

## 判定

到達不明を成功や未実行に数えません。閉じた窓口、権限がない通知、別案件の合図、破損行、一覧取得の失敗を、未読0件と分けます。受信箱の再読時も後から届いた変更を残します。

試験は合成の会話と変更履歴を使います。実際の Issue や会話への送信、作業の委任は不要です。

## 作業中に新しい通知が届いた場合

たとえばAを読んでいる間にBが届き、Aの完了後に受信担当が替わる場合を試します。

1. 最初の待受が閉じている間にAを置きます。再開した担当がAの中身を確かめるまでは未読として残します。
2. Aの読取り位置を保持し、同じ宛先にBを追加します。Aを処理済みにしたときにBまで消えていないことを調べます。
3. 担当の切替後に古い待受からの完了を返します。新しい待受が閉じないことと、同じ作業の受領が2回にならないことを確認します。
4. Bで作業範囲を変えます。元の範囲の未着手作業を止め、開始済みの操作を照合します。変更と無関係な別の依頼は進められる状態にします。

[通知の試験](test_gui_lane.py)、[読取り位置の試験](test_gui_checkpoint.py)、[担当交代の試験](test_gui_handoff.py)では、これらの境界を個別に固定しています。一連の外部サービスの動作を確認したい場合は、送信、既読、着手、受領をそれぞれ同じ依頼に結び付ける証拠が必要です。
