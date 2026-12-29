# 公開資料と計測の追加試験

[通常の回帰試験](../../TESTING.md)はこのフォルダの Python と TypeScript のテストを実行します。以下の比較には公開元で版を確認した外部入力が必要です。ソースから分けた一時領域に用意し、ルートからコマンドを実行します。外部の入力や生成物は配布物に含めません。

## 評価表の集計

[集計器](catalog.py)は 5 ファイルの SHA-256 を照合し、集計の母数、対応表、プロファイルに書かれた説明欄の制限を比較します。プロファイルを設定として読み込んだり、外部エージェントを起動したりする処理はありません。

| 入力先 | 取得するファイル |
| --- | --- |
| `benchmarks.json` | [NVIDIA skills の集計ファイル](https://github.com/NVIDIA/skills/blob/6082b69f5fc93f713e7a5a59f6a54708e34bb82d/benchmarks.json) |
| `fabric.md` | [NeMo Fabric の対応表を含む README](https://github.com/NVIDIA/NeMo-Fabric/blob/2c882de422e118c849a820010bb3b81034f33a85/adapters/README.md) |
| `claude-code.yaml`、`codex.yaml`、`copilot-cli.yaml` | [SkillEvaluator の定義](https://github.com/NVIDIA/SkillEvaluator/tree/54511aaf6cc45d29ba01c19478c536e8de55355c/src/skillevaluator/harness/profiles) |

ファイルは取得時のバイト列を保ち、5 ファイルを置いたディレクトリの絶対パスを `INPUT` に設定します。

```sh
python3 -B experiments/vendor_oss/catalog.py "${INPUT:?}/benchmarks.json" "$INPUT/fabric.md" "$INPUT"
```

## 計測を加えた場合の出力

Linux、C コンパイラ、Node.js 24 を使います。信頼できる [NVTX の固定版](https://github.com/NVIDIA/NVTX/tree/aeda87dd3a913acce29407b6555ddebff98a9e53/c/include)の `c/include` を `NVTX_INCLUDE` に指定してください。[試験](nvtx_probe.py)はこのヘッダーを使って一時ディレクトリに小さな共有ライブラリを作り、ローカルで読み込みます。未確認のヘッダーを指定しないでください。

```sh
python3 -B experiments/vendor_oss/nvtx_probe.py "${NVTX_INCLUDE:?}"
```

正常な入力と空の入力の両方で、計測なし、計測あり、コンパイル時に無効化した場合の標準出力、標準エラー、終了状態を比較します。GPU の性能差や実際のプロファイラへの記録は評価範囲に含みません。
