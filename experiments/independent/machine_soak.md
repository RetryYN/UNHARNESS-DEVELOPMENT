# 3案件の負荷を Windows と WSL で比較する

Windows と WSL を含む同一PCで比較する任意試験です。Git で追跡し、コミットした対象を使います。Windows の PowerShell で、利用する WSL ディストリビューション名を `$distro` に設定してください。WSL 側に Git、Python 3.12 以降、Cargo、Rust、リンカーとロック済み依存のキャッシュが必要です。

## 揃える条件

3案件に各3列の依頼を用意し、各列に同数を投入します。枠数を変え、同じ枠数が毎回先頭に来ないように順序を回転します。各区間で台帳、受理プロセス、照合器を作り直します。

- 受理側では各依頼の待機、終了、失効を測ります。枠待ち中の取消・期限切れと、実行開始後の撤回を分けて再送します。旧操作を再起動せず、消費や返却が重複しないことを確認します。
- Windows 側の CPU、物理メモリと画面合成の標本は、試行の有効区間だけを使います。欠けた標本や期限後の応答を遅延0に置き換えません。画面合成待ちはエディタの入力遅延とは異なります。

## 実行

~~~sh
python3 -B -m unittest discover -s experiments/independent/ -p 'test_machine_soak.py'
~~~

~~~powershell
$out = Join-Path $env:TEMP ("local-trial-" + [guid]::NewGuid() + ".json")
python -B experiments/independent/machine_soak.py --distro $distro --ref HEAD --cpus 6 --jobs 1 --rounds 1 --out $out
~~~

初回の疎通用の短い条件です。性能比較には `--jobs 36 --rounds 3` などで順番を釣り合わせます。出力には実行環境や版、時刻、観測値が含まれます。各試行を別の未使用ファイルに保存し、作業先とは分けます。

[machine_soak.py](machine_soak.py) · [soak.md](soak.md) · [machine_cpu.md](machine_cpu.md)
