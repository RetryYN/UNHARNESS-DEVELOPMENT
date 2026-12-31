# 判定ごとの査読記録

| 既存の読取先 | 使えるもの | 足りないもの | 追記機能 |
|---|---|---|---|
| pr_check.py | verdicts の pr、base、head、family、at、source、verified、result、指摘と作成系列の照合 | 予定ツリーの厳密な一致、独立性の申告、経路、個別の撤回先 | なし |
| measure.py | github と log の観測時刻。GitHub優先と早い方を比較 | 判定内容と版の照合。転記時刻を判定時刻に使えない | なし |
| issue_intake.py | head と evidence の base、ci、updated、result、source、pr_check.py の判定結果 | 個別の履歴と撤回先。updated は判定時刻を保証しない | なし |

## 記録と照合

信頼できる記録担当がリポジトリごとに専用のローカルディレクトリを用意する。
次は架空の入力。pr_check.py の判定に id、tree、kind、independent を加える。

```json
{"pr":123,"id":"review-1","base":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","head":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","tree":"cccccccccccccccccccccccccccccccccccccccc","family":"Claude","independent":true,"kind":"external","at":"2020-01-01T10:00:00+09:00","source":"example/original/1","verified":true,"result":"pass"}
```

```sh
python -B tools/review_records.py "$dir" 123 append < decision.json
python -B tools/review_records.py "$dir" 123 export "$base" "$head" "$tree" --writer Codex > evidence.json
```

全PR分は、`pr_check.py` の報告からSHAを読んで1回で出力する。同じ取得内容で判定し直すため、手で写さない。

```sh
python -B experiments/independent/pr_check.py --save OUT
python -B tools/review_records.py "$dir" all export-report OUT/report.json --writers writers.json > evidence.json
python -B experiments/independent/pr_check.py --snapshot OUT/snapshot.json --evidence evidence.json
```

- writers.json は `{"123": ["Codex"]}` の形で、PRごとに全作成系列を書く。項目が無いPRは台帳の宣言だけで決める（宣言も無ければ不明）。項目があるのに空でない文字列の一覧でないPR（文字列、辞書、null、空の一覧、空白の名前など）は、宣言があっても不明になる。`--writer` も同じ扱い。writers.json が番号をキーにした辞書でない場合と、報告の `pulls` が固有のPR番号を持つ一覧でない場合は、理由を出して終了コード2で終わる。報告の `base`・`head`・`tree` が欠けるか壊れているPRは、そのPRだけを読取不能にする。競合して予定ツリーが無いPRは、差戻しを残し、合格は数えない。

作成系列も同じ台帳に `append` で追記できる。追記してあれば writers.json と `--writer` は省ける。

```json
{"pr":123,"id":"writers-1","kind":"writers","head":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","families":["Codex"],"complete":true,"verified":true,"at":"2020-01-01T09:00:00+09:00","source":"example/original/writers"}
```

- 宣言は対象 `head` ごと。宣言が1件でもあるPRでは、現行 `head` の確認済みで `complete: true` の宣言がすべて一致する時だけ系列が確定する。`head` が進んだ、宣言が食い違う、`--writer` や writers.json と違う場合は不明になる。
- 撤回は別ID、後の時刻、`"withdraws":"writers-1"` の行を追記する（`families` と `complete` は不要）。撤回時刻までのその `head` の宣言はすべて使わないので、訂正は後の時刻で宣言し直す。

- id はPR内の固定識別子。at は発行者の判定時刻。kind は github（GitHub Review）、external（外部査読の転記）、check（機械検査）。source は個別の原判定を確認できる参照先。最新コメントへのリンクだけでは verified を true にしない。
- result は pass（合格）、reject（差戻し）、resolved（指摘の解消確認）、withdrawn（撤回）。指摘は findings に記録する。撤回は別ID、後の判定時刻、撤回根拠、`"withdraws":"review-1"` を持つ行を追記する。同一PR・版・系列・経路の合格か解消確認を撤回できる。差戻しは指摘した系列が現行版を再査読して合格とするか、下記の手順で解消を確認する。
- Claude（Claude Code、Anthropic Claude）、Codex（OpenAI Codex、Codex CLI）、Antigravity（AG、Google Antigravity）を系列ごとにまとめる。大文字小文字と前後の空白を無視する。未知の作成系列があれば一覧は未確定とし、未知の査読系列の合格は使わず差戻しは残す。
- Windows のロック待ちは約10秒で例外になる。追記に失敗したら未保存として同じ行を再送する。
- --writer は作成・共同・子作業・統合に関わった全系列を繰り返し指定する。一部でも不明なら全て省く。独立性、原判定の真正性、系列名の統一、作成者一覧の完全性、現在の3つのSHAは記録担当が確認する。ツールは外部に問い合わせない。
- 出力を pr_check.py の --evidence に渡す。機械検査は台帳だけに残す。現行版と一致しない合格、非独立の合格、撤回済みの合格などは出力で verified を false にする。元の行は変えない。未解決の指摘やGitHubの変更要求を含めた判断は pr_check.py が行う。複数PRの出力は `--evidence` を繰り返してまとめて渡せる。同じPRの writers が出力の間で食い違う場合、そのPRだけを作成系列不明にする。版・判定・作成者の更新ごとに再出力する。
- PR番号別のJSONLをOSのロック下で読み書きする。同じ行の再送は無視する。追記成功は保存だけを示す。撤回先の未着、ID衝突、不整合、破損は出力でそのPRのみ読取不能にする。末尾切断時は追記も止める。破損時は原本を保全し、照合済みの全履歴から別の場所に復元する。手編集・削除の検出、分散ロック、自動収集、CIの代替は対象外。

## 差戻し後に査読者が修正に参加した場合

作成系列に修正参加者を加える。元の査読者は自分が差し戻した内容について、修正版で解消を確かめた記録を追記する。例えば次は Claude が同じ PR の外部査読で発行した `reject-1` の解消を確認した架空の例。

```json
{"pr":123,"id":"resolved-1","base":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","head":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","tree":"cccccccccccccccccccccccccccccccccccccccc","family":"Claude","independent":false,"kind":"external","at":"2020-01-01T11:00:00+09:00","source":"example/original/resolution-1","verified":true,"result":"resolved","resolves":["reject-1"]}
```

記録担当は原判定と解消確認の発行元を照合してから `verified` を設定する。解消確認は同じ系列・経路が先に発行した確認済みの差戻し ID を `resolves` に列挙し、現行の base・head・tree に結び付ける。対象外の差戻し、GitHub の変更要求や未解決の会話は残る。解消確認は合格や試験削除の承認に数えない。未関与の別系列が現行版に合格を出すまで独立判定は完了しない。

## 合流時の照合

本番の照合には GitHub CLI と、候補から変更できない信頼済みの版の [merge_evidence.py](../../tools/merge_evidence.py) を使う。実験用の CI 定義は使わない。対象リポジトリ専用の非公開の台帳を候補の作業先から分離し、原判定と担当の関与を確認できる記録担当だけが追記する。台帳は署名検証や権限管理を代行しない。

1. 作成・選定・修正・統合と子作業の全系列を、対象 head に対する確認済みの `writers` 行に記録する。判定行には `repository`（所有者名とリポジトリ名をスラッシュで結んだ値）も記録する。合格には `mission` が `red-team`、`revoked` が false、`expires` が有効期限（時差付き）、`component` と `composition` が別々の監査根拠への参照であることが必要。原判定の確認前に合格を記入しない。
2. `python -B tools/merge_evidence.py OWNER/REPO PR番号 台帳ディレクトリ` を実行する。GitHub で現在の base・head・合流予定ツリーと両ワークフローの実行元、実行版、完走を照合し、記録の一致と有効性を確認する。合格時は対象版とジョブ番号だけを返す。外部への書き込みやマージはしない。
3. 合流担当が GitHub 上の変更要求と未解決の会話、現在の委任、監査原本と撤回の有無を別途確認する。照合した head に対してのみ、信頼された記録担当がコミットステータス `independent-review` を成功として発行する。説明には公開可能な版の参照だけを載せる。確認不能なら保留、失効・差戻しなら同じ対象のステータスを更新して合流を止める。公開ステータスの発行権限だけでは査読者の独立性は保証されない。
4. 合流直前に同じ対象を再照会し、有効期限とステータス発行元を確認する。版が変われば改めて検査・判定を行う。合流後は main の実際のツリーと両ジョブを確認する。初回導入や検査器の変更時は従来の信頼済み手順で原本と GitHub の記録を直接突き合わせ、候補の出力だけで自己承認しない。

[pr_flow.py](../../tools/pr_flow.py) は、上の照合を呼び出して PR を必須 CI から受領までつなぐ。`next` は対象版の次の一手を1つ返し、確認できなければ理由を付けて `hold` とする。`record` は査読者の合格か差戻しを標準入力の JSON から台帳へ追記し、指摘と重大度を変えない。原判定と作成系列を確認済みなら、作成系列の行も加える。差戻しと Low を超える未解決の指摘は、未確認の項目や作成系列の食い違いがあっても記録し、合流を保留させる。合格は全項目の確認後だけ受け付け、確定した作成系列と食い違えば書き込まない。食い違った宣言の撤回、解消確認、合格の撤回には `review_records.py` の `append` を使う。`receive` は対象の作業が受領待ちであることと本線 CI の成功を確かめ、受領と元の依頼・基準版を加えた対応表と、再計算した残作業を出力する。合流とステータスの発行は行わない。入力の形は[合成例](../../tools/test_pr_flow.py)を参照する。

## 合成入力での確認
[記録処理の試験](../../tools/test_review_records.py)で、現行版と異なる合格、撤回先の食い違い、同じ判定の再送、作成者の関与を検査します。判定を確かめるときは、頭の版に加えて基準版と合流予定のツリーも照合してください。
