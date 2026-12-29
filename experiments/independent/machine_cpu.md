# 同時実行枠と CPU 割当を分けて比較する

Windows と WSL を含む同一PCで比較する任意試験です。Git で追跡し、コミットした対象を使います。Windows の PowerShell で、利用する WSL ディストリビューション名を `$distro` に設定してください。WSL 側に Git、Python 3.12 以降、Cargo、Rust、リンカーとロック済み依存のキャッシュが必要です。

## 変える条件

1. CPU 割当を一定にして同時実行を5・6・9枠に変えます。次に枠数を固定し、試験用のプロセスだけ CPU 割当を変えます。二つの変更を同じ効果として扱いません。
2. 各条件が先頭と末尾に偏らないように順序を回転させます。失敗を挟んだ列も、後続の枠を占有したままにしないことを確かめます。
3. 9件が同時に終わったときは、元の受理先と開き直した受理先の両方で再照会します。終了記録と予約を照合し、再照会による起動数は0件であることを確認します。

## 手順

~~~sh
python3 -B -m unittest discover -s experiments/independent/ -p 'test_machine_cpu.py'
~~~

~~~powershell
$out = Join-Path $env:TEMP ("local-trial-" + [guid]::NewGuid() + ".json")
python -B experiments/independent/machine_cpu.py --ref HEAD --distro $distro --jobs 36 --out $out
~~~

出力には実行環境や版、時刻、観測値が含まれます。各試行を別の未使用ファイルに保存し、作業先とは分けます。

件数毎秒、待ちの p90、全件終了、CPU時間、メモリを対にします。PID が再利用された場合と標本が欠けた場合は集計不能として扱います。試験外の負荷や、別の作業の活動を試験プロセスの消費に含めないようにします。

[machine_cpu.py](machine_cpu.py) · [machine_soak_batch.py](machine_soak_batch.py) · [machine_soak_matrix.md](machine_soak_matrix.md)
