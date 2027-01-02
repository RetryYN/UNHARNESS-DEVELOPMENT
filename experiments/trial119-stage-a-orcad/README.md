# Issue #119 実験2 段A（Orca の初期設定のサーバー `orcad`）

合格した段A（run 53271286791）の台本を、Orca の実行形態だけ `electron` から `orcad` に変えたもの。分離・代役・判定・片付け・受け入れた害は段A と同じで、ここには違いだけを書く。元の説明は `trial119-stage-a/README.md`。**合格しても、段C の実行や移行の許可にはならない。**

## なぜ、変数を消すだけでは足りないか（Orca v1.4.329、`5295be1d`）

- `orca serve` は、何も指定しなければ `orcad` を選ぶ（`src/main/orcad/serve-startup/orcad-local-serve-selection.ts:58-127`）。**準備か事前検査に失敗すると、標準エラーに1行出すだけで、黙って Electron に切り替わる。**
- `orcad` は専用の Node 24.22.3 で動く。Windows の配布物には入っておらず（`.runtime-node` にハッシュだけがある）、初回にダウンロードする。**ネットワークのないコンテナでは必ず失敗し、Electron になる。**
- そこで、同じ Node を runner の側で取得・照合し、Orca が先に見る置き場所（`orcad-artifacts\node\<ハッシュ>\node.exe`、`src/main/node-runtime/pinned-runtime-materializer.ts`）へ、起動の前に置く。ハッシュは Orca のソースの固定値で、nodejs.org の公開値とも一致した。Orca 自身も照合する。
- 設定の移行と、`settings.get` の答え方は、`electron` の時と同じ処理を通る（`src/main/backend/core-runtime-activation.ts`、`runtime-client-settings-shape.ts:27-50`）。書く設定は変えていない。

## 変えた箇所と理由

| ファイル | 変更 | 理由 |
|---|---|---|
| `stage-a.mjs` | 対象を `orcad` だけにした | T3 Code と `electron` は合格済み |
| 同 | `window: true` を外した | `orcad` は窓を作らない。窓の失敗を理由に並べない |
| 同 | 取得と照合を `fetched` に分け、Node も取得する | 上の理由。失敗は `runtime-not-fetched`・`runtime-hash` と出す |
| 同 | 段階 `server-kind` と、理由 `electron-instead` を足した | Electron に戻ったら合格にしないため |
| 同 | 第2段の上限を16分から18分にした | 下の起動待ちの延長の分 |
| 同 | 途中結果の保存を、失敗したら50ミリ秒おきに10回まで試す | 手元の検査で、置き換えが一瞬だけ失敗し、全体が止まった。元の段A にもある弱さ |
| 同・ワークフロー | ワークフロー名、ブランチ名、フォルダ名、SHA-256 | 別の実行と混ざらないため |
| `inside.mjs` | `ORCA_SERVE_RUNTIME` を外し、Node を置く | 利用者の初期設定と同じ選び方をさせる |
| 同 | 実行形態を確かめる `kind` を足した | 下の節 |
| 同 | 標準エラーを読み、決めた文に当たったかだけを残す | 切替えと起動の失敗の理由は、ここにしか出ない |
| 同 | 起動待ちを180秒から300秒にした | 初回は、`orcad` の部品の照合と複製が加わる |
| 同 | 代役に渡す製品名を `orca` に固定した | 代役のコードを変えないため |
| 同 | 応答したサーバーを1つのプロセスに結び付け、**完了の直前にもう一度確かめる** | 点検の指摘。1回だけの確認では、通知の直後に落ちた・交代したサーバーを合格にしてしまう |
| `stage-a.mjs` | 理由 `server-replaced`（不成立）と `server-unmatched`（判定不能）を足した | 上の確認の結果を出すため |
| `details.mjs` | 手がかりの項目を足した | 新しい手がかりを通すため |
| `probe.mjs`、`stand-in.mjs` | **変更なし** | |

## どちらが動いたかの確かめ方

起動の後に1回、**完了の直前にもう1回**、次の3つが同じ1つのサーバーを指すことを確かめる（`server`）。

1. Orca が書く `orca-runtime.json` の `runtimeId`・`pid`・`startedAt`。`runtimeId` はサーバーのプロセスごとに作られる乱数で、自分の番号と一緒に書かれる（`runtime-metadata-publication.ts:29-40`）。
2. その番号のプロセスの、生成時刻と実行ファイル。生成時刻が `startedAt` より後なら、番号を使い回した別のプロセスとして扱う。
3. 最後に、`orca status` へのサーバー自身の答え。`runtimeId` と番号が 1 と同じこと。

起動の後の確認では、実行ファイルが、置いた Node の複製（`orcad-artifacts\win32-x64\runtimes\node-<ハッシュ>\node.exe`）なら `server-kind 成立 ok`、`Orca.exe` なら `不成立 electron-instead`、ほかは `判定不能 unknown-answer`。成立しなければ、親を起動しない。標準エラーの文は手がかりで、合否には使わない。

完了の直前の確認では、`runtimeId`・番号・生成時刻・実行ファイルの4つが、起動の後と全部同じ時だけ `driver-finished 成立 ok` になる。

| 直前の確認の結果 | 出す語 |
|---|---|
| 最初のサーバーのプロセスがなく、ほかも答えない | `driver-finished 不成立 server-exited` |
| 別のサーバーが答えた（4つのどれかが違う） | `driver-finished 不成立 server-replaced` |
| 最初のプロセスは残っているが、答えない・答えが食い違う・調べられない。**4つのどれかが読み取れない時もここに入れ、交代とはしない** | `driver-finished 判定不能 server-unmatched` |

どれが食い違ったかは、`detail driver-finished` の `answer-…`、`same-…`、`first-server` に出る（値は出さない）。

**この確認を待つ間に代役が悪い結果を書くこともあるので、確認が全部終わった後、合格を出す直前に、代役の記録をもう一度読む。** 読んでから合格を出すまでに、待つ処理は入れない。

この確認は、失敗する時に最大360秒（120秒の待ちが3回）かかる。ここへ来るのは前の段階が全部成立した時だけで、どの待ちも上限まで延びなければ第2段の18分に収まる見込み。収まらなければ `driver-finished 判定不能 timeout` になり、合格にはならない。

| `detail server-kind` の項目 | 意味 |
|---|---|
| `said-orcad`、`said-electron` | Orca がどちらを選んだと言ったか |
| `why-slot` と `why-download` | Node を置き場所で見つけられず、取得に行った |
| `why-terminals`、`why-preflight` | 端末用の部品の事前検査に落ちた、または答えなかった |
| `why-template`、`why-selection`、`why-profile` | ひな形がない、選ぶ処理の失敗、SSH の設定の判定 |
| `stop-data-root` | `orcad` がデータ置き場の権限を絞れず、起動を拒んだ。`ContainerUser` で通るかは未確認 |
| `stop-readiness`、`stop-process-table`、`stop-runtime`、`stop-startup` | 起動前の検査、プロセス一覧、Node の照合、その他の起動の失敗 |
| `server-exit count-数` | 起動した `orca serve` の終了コード（999 で頭打ち）。78 は `orcad` の設定の誤り |

`orcad` が起動を拒んだ時は Electron に戻らず、`server-start 不成立 server-exited` になる。この時も上の手がかりが出る。

## 使い方と、結果の次

`trial-119-stage-a-orcad` ブランチから `main` へ、ワークフローとこのフォルダだけを変えた下書き PR を開く。題名に、査読済みの head の完全な SHA を入れる。開いた時の1回だけ、1つの VM で動く。

| 結果 | 段C の Orca |
|---|---|
| `orcad all 合格` | `orcad`。`electron` は参考 |
| それ以外（`electron-instead`、判定不能を含む） | `electron`。「Orca の初期設定ではない」と全部の表に書く |

台本の不具合（`script-fault`）なら、元の段A と同じく、直して点検をやり直し、1回だけ再実行する。

取得は Node の約94 MB が増える。1ジョブは、段A と同じ15〜20分の見込み。上限は60分のまま。
