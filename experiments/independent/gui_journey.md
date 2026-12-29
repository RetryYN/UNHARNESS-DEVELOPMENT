# 3つの会話の接続、切断、再開

[MCP の試験環境](protocol.md)を使い、3本のローカル接続で依頼をやり取りします。参加者と使用量は合成です。

[gui_journey.py](gui_journey.py) · [gui_roundtrip.py](gui_roundtrip.py) · [gui_dispatch.py](gui_dispatch.py)

## 試験手順

最初に接続の識別、作業先、期限を合わせ、1組ずつ応答を確認します。3人目が遅れる場合、別の作業先、応答なし、切断、停止後の遅着を加えます。各手順で登録済み依頼と未決の予約を照会し、復旧後の差を取ります。

リポジトリのルートから実行します。

~~~sh
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_roundtrip.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_delivery.py'
python3 -B experiments/independent/gui_journey.py
~~~

## 判定

6方向は宛先を確認できた返信で数えます。送信側の終了回数や接続数を返答数に使いません。再接続で同じ依頼を二重予約せず、失効後は旧担当の返答で新しい担当の作業を閉じないことを確認します。

[使用量の照合](gui_usage.md)と[引継ぎ](gui_live.md)を個別に検証できます。ブラウザ、実エディタの表示、利用契約の残量や料金はこの試行の対象外です。
