# 依頼、交代、受領を同じ作業で照合する

連絡担当が作業を引き継ぐ際、元の依頼と担当世代、委任できる範囲、未確定の消費が残っているかを確認します。使う会話はすべて架空です。

[gui_delivery.py](gui_delivery.py) · [gui_dispatch.py](gui_dispatch.py) · [gui_recovery.md](gui_recovery.md)

## 試験手順

- 対象版、依頼、担当、世代、宛先、期限を先に固定します。連絡だけの応答と作業結果を分離します。
- 途中で作業枠が尽きる、停止確認が途中で切れる、後任の着手後に旧担当の結果が届く条件を作ります。
- 提出から受領までの間に範囲を変えます。処理可能な依頼と、変更した対象だけを保留すべき依頼を同時に置きます。

リポジトリのルートから実行します。

~~~sh
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_handoff.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_delivery.py'
~~~

## 判定

停止の要求と確認を分けます。未実行の証拠がない場合は、元の枠を未使用として返しません。旧担当の遅着を記録しても、現在の担当への委任や受領を上書きしないことを確認します。

負荷を比べる場合は[同時実行の試験](machine_soak_matrix.md)で、通信と実作業を別々に数えます。ここでの状態遷移から実会話への到達率は計算できません。
