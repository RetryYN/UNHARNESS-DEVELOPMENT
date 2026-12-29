# 任意の入力で候補を比較する

外部のソースや実際の履歴を前提にしていた比較を、合成の入力だけで動く形にした手順です。リポジトリのルートで実行します。Python 3.12 以降と Node.js 24 を使い、パッケージの追加や認証は不要です。結果は候補の採用や合流の許可を意味しません。

| 比較 | 既定の実行 | 別の入力 |
| --- | --- | --- |
| 循環依存を切る順序 | `node experiments/build_order/cycle_probe.mjs` | [合成の3ファイル](build_order/fixtures/merge_gate/cli/pr-merge.ts)と同じ入口を持つフォルダ |
| 査読の独立性と順位 | `node experiments/build_order/governance_probe.mjs` | 順位表の JSON |
| 試験の選択と実際の起動 | `python3 -B experiments/independent/cms.py` | 2 版の Git ツリー一覧、選択スクリプトとその SHA-256 |
| 通知・状態・待ち行列の候補 | `node --experimental-vm-modules experiments/independent/ut_candidates.mjs` | [同じ関数](independent/fixtures/candidate/review.ts)を公開するフォルダと SHA-256 |
| 切替え・受信・重複の候補 | `node --experimental-vm-modules experiments/independent/ut_followup.mjs` | 同上（[followup.ts](independent/fixtures/candidate/followup.ts)） |
| 純粋関数の照合 | `python3 -I -S -B experiments/reuse/upstream.py` | `--source` と `--pins` |
| 影響・締め・選択・停滞・復旧 | `node experiments/reuse/ut-probe.mjs` | [同じ関数](reuse/probe_rules.mjs)を公開する `.mjs` |
| 受付処理の動作と所要時間 | `python3 -B experiments/runtime_history/measure.py` | `--benchmark --rounds 15` で直接起動と比較 |
| PR 一覧の観測 | `python3 -B experiments/shadow/capture.py` | 保存した一覧の `--pages`、または `--github` |

別の入力を渡すと、その中のコードを実行する比較があります。内容を確認したソースだけを、認証情報のない使い捨ての環境で使ってください。SHA-256 は確認した版との一致を調べるもので、安全性は保証しません。`node:vm` や関数の抜き出しも、悪意のあるコードを隔離する仕組みではありません。

`capture.py --github` だけは外部に接続します。`gh` の読み取り権限で、指定したリポジトリの PR 一覧を 2 回取得します。`--repo` と、[start.json](shadow/start.json) と同じ形式でそのリポジトリから作った `--baseline` が必要です。出力には PR 番号、版、時刻が残るため、非公開の対象の結果を公開資料に貼り付けないでください。

## 登録名を実行せずに読む

[cms_registry.mjs](independent/cms_registry.mjs) は、試験のコードを動かさずに登録名を取り出します。ESTree 互換の `parse` を持つ解析器（例: acorn）は別途用意し、内容を確認した版の SHA-256 を渡します。

```sh
node experiments/independent/cms_registry.mjs PARSER.js SHA256 < input.json
```

入力は `{"root":"対象","files":["a.test.ts"],"prefixes":{}}` です。直接書かれた値、相対 import した定数、`for...of` の表を扱います。`test.each`、条件付きの登録、実行時に決まる名前では、件数を推測せずに停止します。出力は [cms_registry.py](independent/cms_registry.py) の `compare_group` に渡せます。

## 照合プログラムを含む一連の処理を比べる

次の 2 つは、固定した版の書き出しと使い捨ての台帳を使い、照合、許可、起動、受領、再照会を通して計測します。`--sha` にはこのリポジトリのコミットを指定します。Git のない場所では、書き出し済みのフォルダを `--root` に指定します。計測中に入力を一時的に変えて戻すため、`--root` には使い捨ての写しを使ってください。

```sh
python3 -B experiments/independent/compare_chain.py --sha COMMIT --candidate "$BUILD_DIR/release/snapshot-probe"
python3 -B experiments/independent/direct_swap.py --sha COMMIT --candidate "$BUILD_DIR/release/examples/runtime_digest"
```

候補の作り方は[部品の比較](reuse/README.md)を参照してください。`runtime_digest` は同じ `cargo build` に `--example runtime_digest` を付けて作ります。`compare_chain.py` は `--candidate` を省くと Node.js 版と照合なしだけを比べます。Windows では子プロセスの CPU 時間を取得できず、出力の `child_cpu` が `false` になります。計測値はその端末と入力に限った参考値です。

## 試験

```sh
node --test experiments/build_order/*_probe.test.mjs experiments/independent/cms_registry.test.mjs experiments/independent/ut_candidates.test.mjs experiments/reuse/ut-probe.test.mjs
python3 -B -m unittest discover -s experiments/independent -p test_cms.py
python3 -B -m unittest discover -s experiments/independent -p test_compare_chain.py
python3 -B -m unittest discover -s experiments/reuse -p test_upstream.py
python3 -B -m unittest discover -s experiments/runtime_history -p test_measure.py
python3 -B -m unittest discover -s experiments/shadow -p test_capture.py
```

条件を一箇所だけ弱めた候補が、対応する反例で不一致になることも確かめます。`compare_chain` の試験では Python の代用品で通信形式を確認します。Rust の候補の動作と速度は含みません。`cms_registry` の試験は Node.js 24 に同梱された内部の解析器を使うため、Node.js の版を変えたら再確認してください。
