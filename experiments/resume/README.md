# 中断された操作を通常の処理と LangGraph で再開する

[ホストの処理](host.py)を共通にして、再開の方法だけを変えます。標準の試験と集計には外部のモデルも追加ライブラリも必要ありません。

~~~sh
python3 -B experiments/resume/summarize.py experiments/resume/results.jsonl
python3 -B -m unittest discover -s experiments/resume -p 'test_*.py'
~~~

[同梱の集計入力](results.jsonl)は形式確認用の合成データです。時間やメモリの値を実測結果として引用しないでください。

## 条件

- [比較](compare.py)は発行、予約、復旧登録、判定発行、実行委任の公開、照合、受領確定直前、確定直後の8段階でプロセスを終了します。直前は Node 受領処理も終了します。別件を先に完了させてから再開し、送出、受領、復旧の開始・完了と実行IDの対応、枠解放をホストDBから検査します。
- さらに照合後に撤回・再割当して旧担当を再開します。正常例と反例を別に数え、実行失敗を正しい拒否に含めません。候補だけの明示的な interrupt と Command による再開1例は比較母数から外します。
- [候補](worker.py)は各段の保存を同期にし、強制終了後は同一キーで入力なしの再開を実行します。決まった応答の模擬判定だけを使います。両方式とも別プロセスを -I -S で起動し、候補だけ一時依存を読み込みます。環境変数を絞り、外部トレースを無効化し、Pythonの名前解決・接続・データグラム送出を監査イベントで拒否します。LLMや外部記録は利用しません。OS全体の通信遮断を実証する試験ではありません。
- [計測](meter.py)はワーカー起動から終了までの実時間、Windows Job Object 内のCPU時間（カーネルとユーザーの合計）、同時点の最大コミットメモリを記録します。Nodeと判定発行元を含みます。最大コミット量は常駐メモリと異なります。親の準備・後検証、依存の導入、比較用のGit展開は区間外です。各例は各方式1回、毎回新規プロセスです。キャッシュの差や他の負荷があり、常駐時の費用や実作業の短縮率は未確認です。

## 実際に比較する場合

任意の依存と Node.js 24 を使う比較は Windows x64 で行います。[固定した依存一覧](versions.txt)を確認してから、PowerShell で新しい一時先に入れます。次のインストールはパッケージ配布元に接続します。

~~~powershell
$deps = Join-Path $env:TEMP ("resume-" + [guid]::NewGuid())
python -B -m pip --isolated --disable-pip-version-check install --no-cache-dir --no-compile --only-binary=:all: --target $deps -r experiments/resume/versions.txt
$result = Join-Path $env:TEMP ("resume-result-" + [guid]::NewGuid() + ".jsonl")
python -B experiments/resume/compare.py $deps | Set-Content -Encoding utf8 -LiteralPath $result
python -B experiments/resume/summarize.py $result
~~~

受領前の停止、確定後の再開、撤回と交代を分けます。重複受領、失効した担当による実行、解放漏れをまず照合し、その後で起動時間とメモリを比べます。
