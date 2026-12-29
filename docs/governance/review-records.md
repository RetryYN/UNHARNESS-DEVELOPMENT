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
- result は pass、reject、withdrawn。指摘は pr_check.py の findings に記録する。撤回は別ID、後の判定時刻、撤回根拠、`"withdraws":"review-1"` を持つ行を追記する。同一PR・版・系列・経路の合格だけを撤回できる。差戻しは pr_check.py に残し、同系列による後の現行版合格で解決する。
- Claude（Claude Code、Anthropic Claude）、Codex（OpenAI Codex、Codex CLI）、Antigravity（AG、Google Antigravity）を系列ごとにまとめる。大文字小文字と前後の空白を無視する。未知の作成系列があれば一覧は未確定とし、未知の査読系列の合格は使わず差戻しは残す。
- Windows のロック待ちは約10秒で例外になる。追記に失敗したら未保存として同じ行を再送する。
- --writer は作成・共同・子作業・統合に関わった全系列を繰り返し指定する。一部でも不明なら全て省く。独立性、原判定の真正性、系列名の統一、作成者一覧の完全性、現在の3つのSHAは記録担当が確認する。ツールは外部に問い合わせない。
- 出力を pr_check.py の --evidence に渡す。機械検査は台帳だけに残す。現行版と一致しない合格、非独立の合格、撤回済みの合格などは出力で verified を false にする。元の行は変えない。未解決の指摘やGitHubの変更要求を含めた判断は pr_check.py が行う。複数PRの出力は `--evidence` を繰り返してまとめて渡せる。同じPRの writers が出力の間で食い違う場合、そのPRだけを作成系列不明にする。版・判定・作成者の更新ごとに再出力する。
- PR番号別のJSONLをOSのロック下で読み書きする。同じ行の再送は無視する。追記成功は保存だけを示す。撤回先の未着、ID衝突、不整合、破損は出力でそのPRのみ読取不能にする。末尾切断時は追記も止める。破損時は原本を保全し、照合済みの全履歴から別の場所に復元する。手編集・削除の検出、分散ロック、自動収集、CIの代替は対象外。

## 合成入力での確認
[記録処理の試験](../../tools/test_review_records.py)で、現行版と異なる合格、撤回先の食い違い、同じ判定の再送、作成者の関与を検査します。判定を確かめるときは、頭の版に加えて基準版と合流予定のツリーも照合してください。
