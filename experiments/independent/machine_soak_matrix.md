# 受理側と画面側を同時に動かす試験

Windows と WSL を含む同一PCで比較する任意試験です。Git で追跡し、コミットした対象を使います。Windows の PowerShell で、利用する WSL ディストリビューション名を `$distro` に設定してください。WSL 側に Git、Python 3.12 以降、Cargo、Rust、リンカーとロック済み依存のキャッシュが必要です。

## 比較表

| 条件 | 固定するもの | 記録するもの |
| --- | --- | --- |
| 受理側のみ | 依頼順、対象版、照合器 | 起動数、予約、失効、結果の確定、SQLite の待機 |
| 連携側のみ | 3本の接続と各方向の合成依頼 | 連絡・作業の別、応答、最終受領、再送時の起動 |
| 併用 | 単独と同じ入力・資源条件 | 両側の有効区間、処理量と長い待ち、欠けた標本 |

初回の順序を逆にした周も用意します。完走した同じ条件で速さを比較し、中断した試行はどの工程で何件が残ったかを別表で報告します。

## 停止と復旧の観測

- [ロック競合](machine_soak_lock.py)では、監督が生存を調べている間に SQLite の書込みを保持します。取得不能を終了と同一視しません。
- [確定前後の競合](machine_soak_finalize.py)では、予約後の起動前と子の終了後で書込みを遅らせます。未実行、実行中、終了済みで結果が未確定の3状態を分けます。
- [一斉終了後の照会](machine_soak_batch.py)では、同じ受理先と新しい受理先で終了記録を照合します。返答消失後の再送でも新しい起動や再精算があれば失敗です。

[観測者](machine_soak_process.py)は開始前と終了後を負荷区間から切り離します。プロセス別の差分は PID と生成時刻が連続する標本でのみ取り、親子関係で試験側とエディタ側を分けます。共有ページを含むメモリ量を重複して加算しません。

## 実行

~~~sh
python3 -B -m unittest discover -s experiments/independent/ -p 'test_machine_soak_matrix.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_machine_soak.py'
~~~

Windows で [SDK を導入した Python](../../LOCAL.md) のパスを `$sdk` に指定します。最初は小さい入力で疎通を見ます。計測に使う場合は各条件の順序を揃え、測定対象の版と観測器の版を控えます。

~~~powershell
$out = Join-Path $env:TEMP ("local-trial-" + [guid]::NewGuid() + ".json")
python -B experiments/independent/machine_soak_matrix.py --ref HEAD --sdk $sdk --distro $distro --observer paired --jobs 1 --relay-jobs 1 --rounds 1 --out $out
~~~

出力には実行環境や版、時刻、観測値が含まれます。各試行を別の未使用ファイルに保存し、作業先とは分けます。

[machine_soak_matrix.py](machine_soak_matrix.py) · [machine_soak_relay.py](machine_soak_relay.py) · [gui_load.py](gui_load.py) · [machine_soak.md](machine_soak.md) · [machine_feedback.md](machine_feedback.md)

## 中断した試行を比較するとき

開始前の枠待ち、起動直前の予約、子処理の終了、記録が確定するまでの4区間を区別します。短い待ちで要求を返しても、最終記録が残っていない時間まで短縮したとは限りません。

- 完走した組は、同じ並列数、同じ投入間隔、同じ対象で対にし、候補を先に試す順と後に試す順の双方を残します。
- 片側で受理に失敗した組には、未起動の件数、起動済みの件数、未精算の件数を残します。速さの集計から除いた理由と母数を併記します。
- 受理側だけの試験と画面側を同時に動かす試験では、同じリソースを使います。CPUの使用量、画面の更新、メモリの山を別に取り、両環境の割合を足して空き容量とはみなしません。

[試行の順序](load_plans.json)と[単一環境で競合を作る例](measurements.md)を使って、実機での実行前に条件を絞れます。
