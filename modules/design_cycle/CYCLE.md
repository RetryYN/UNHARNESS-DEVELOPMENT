# 設計から試験を導き、反例を上流に戻す

[18工程と5つの深度](../../docs/design/process.md)のうち、05〜07を案件ごとに選びます。予測を事例に照会し、設計の期待だけでは見落とす欠陥を、要求側の例・意図的に壊した版・隔離先の記録で探します。プログラムは差し戻し案を出します。要件の書換えや配備は実行しません。

## 使い方

リポジトリ直下で実行します。通常の計算はPython標準ライブラリを使い、外部へ障害記録を送りません。HTMLの出力先は未作成のファイルを指定します。

~~~sh
python3 -B modules/design_cycle/cycle.py --input docs/design/cartridge.template.json
python3 -B modules/design_cycle/cycle.py --pack unharness --json
python3 -B modules/design_cycle/cycle.py --pack unharness --pack cms --pack media --probes --html /tmp/design-cycle.html
python3 -B modules/design_cycle/cycle.py --risk release
python3 -B -m unittest discover -s modules/design_cycle -p 'test_*.py'
~~~

- 最初の[記入例](../../docs/design/cartridge.template.json)は、日次集計を題材にした実行可能なひな形です。Standardに05と06を追加し、標準の07につなぎます。締め時刻後の訂正は期待未定のまま03へ返します。計算は69件で、下の3案件とは別集計です。
- `--pack` で対象を絞れます。指定しない場合は `packs` 内を探索します。新規案件は定義1ファイルで試せます。`--input` は指定ファイルを直接読みます。壊れた定義は `errors` に残し、他の案件は続行します。
- `--json` は入出力と期待、照会元、未確認の問い、戻り先を含みます。標準出力が UTF-8 以外（CP932 など）のときは `ensure_ascii=True` に切り替えて文字化けを防ぎます。通常の標準出力（`--observations` の判定表示）・HTML・JSON は採点側の記録です。[独立観測用](../../docs/design/README.md#コマンドと証拠の扱い)には中立な操作票を使います。
- `--probes` は計画に結合試験を含む場合だけ、登録済みの隔離先を実行します。全件にはLinux、SQLiteが利用できるPython、FFmpeg、ffprobeが必要です。
- 重点試験案の実施は `--target`（試験する版）と `--key`（鍵のファイル）を指定して追えます。`--target` と `--key` は `--assign` または `--observations` と組でのみ使え、`--json` 単独など他の用途では指定できません。`--assign` は、期待が決まっている案だけを、`expect` の欄を含まない作業票の一覧にします。`--json`・`--html` とは併用できません。再起動後などに `--assign` へ `--observations` を併用すると、既存の結果行を `--observations` 単独時と同じ規則で検証し（`null` を含む非一覧や破損行は票を出さず終了値 2 で拒否）、現在 `pending`（未実施）の案だけを作業票として再発行します（実行中・受領済みの案は二重発行しません）。結果を渡すときも同じ鍵と同じ `--precedents` の有無を使います。
- **記録前の二重起動と票の取り違えを防ぐ手順**: 観測者を起動する**前**に、選んだ票へ一意の `run`・`state: "running"`・`observed: null`・`match: null`・`expect: null` を付与し、**既存の観測行を残したまま**排他ロックまたは一時ファイルからの原子的置換（`os.replace`）で観測ファイルへ保存してから観測者を起動します。観測が終わったら、`tasks.json` ではなく**観測ファイル内の該当 `run` の `running` 行**から票を特定して `state: "observed"` の行を追記・原子的保存します。これにより、実行中に再起動して `tasks.json` を作り直した後で前の観測結果が遅れて届いても、必ず起動時に記録した票に付き、未実施の票が受領済みになることはありません。別の鍵や別版などで使われなかった行がないか確かめる場合は、`--observations` 単独（または `--json`）の `ignored` を確認します。
- **前提・保管場所・止まった位置ごとの戻り先**: 鍵と空の観測ファイル（`[]`）は、最初の票を発行する前に呼出し側が1回だけ作ります。道具は鍵を作らず、ファイルの読取り権限も確かめません。鍵・作業票・観測ファイルはリポジトリの外の、再起動後も消えず保管する人だけが読めるフォルダ（下の例では `$WORK`）に置き、場所を控えて再起動後も同じ `$WORK` を使います（OS の一時フォルダは再起動で消えるため避けます）。鍵はリポジトリには入れず、観測者にも渡しません。既存の鍵と観測ファイルは上書きしません。以下の手順例は POSIX シェル（Linux / macOS の `sh`・`bash`、Windows の Git Bash。Windows で `python3` がない環境では `python` に読み替え）で動作確認しています。Windows PowerShell 5.1 ではリダイレクト `>` が UTF-16 で保存するため、PowerShell では UTF-8 で書き出す（Python からファイルへ直接書くなど）必要があります。

~~~sh
# 0. リポジトリ外の保管フォルダを指定し、初回だけ鍵と空の観測ファイル（[]）を作る（既存ファイルは上書きしない）
WORK="${WORK:?set WORK to a persistent folder outside this repo}"
mkdir -p "$WORK"
python3 -B -c "import pathlib, secrets, sys; w=pathlib.Path(sys.argv[1]); k=w/'focus.key'; o=w/'observations.json'; k.exists() or open(k,'x',encoding='ascii').write(secrets.token_hex(32)); o.exists() or open(o,'x',encoding='utf-8').write('[]')" "$WORK"

# 1. 初回も再起動後も同じコマンドで未着手（pending）の票だけを取得し tasks.json を更新する
python3 -B modules/design_cycle/cycle.py --input docs/design/cartridge.template.json --target v1 --key "$WORK/focus.key" --assign --observations "$WORK/observations.json" > "$WORK/tasks.json"

# 2. 観測者を起動する前に、先頭票へ一意の run と running を付与し、既存の観測行を残したまま一時ファイルから原子的に保存する
python3 -B -c "import json, os, pathlib, sys; w=pathlib.Path(sys.argv[1]); obs=w/'observations.json'; rows=json.loads(obs.read_text(encoding='utf-8')); assert not any(r.get('run')==sys.argv[2] for r in rows), 'duplicate run'; t=json.loads((w/'tasks.json').read_text(encoding='utf-8'))[0]; rows.append(dict(t, run=sys.argv[2], state='running', observed=None, match=None, expect=None)); tmp=w/'observations.json.tmp'; tmp.write_text(json.dumps(rows, ensure_ascii=False), encoding='utf-8'); os.replace(tmp, obs)" "$WORK" run-1

# 3. 観測が終わったら、tasks.json ではなく observations.json 内の該当 run の running 行から票を特定し、observed を追記して原子的に保存する
python3 -B -c "import json, os, pathlib, sys; w=pathlib.Path(sys.argv[1]); obs=w/'observations.json'; rows=json.loads(obs.read_text(encoding='utf-8')); started=[r for r in rows if r.get('run')==sys.argv[2] and r.get('state')=='running']; assert len(started)==1, 'running row not found'; base={k: started[0][k] for k in ('id','target','definition','tag','action','observe')}; rows.append(dict(base, run=sys.argv[2], state='observed', observed=sys.argv[3], match=None, expect=None)); tmp=w/'observations.json.tmp'; tmp.write_text(json.dumps(rows, ensure_ascii=False), encoding='utf-8'); os.replace(tmp, obs)" "$WORK" run-1 "observed-1"
~~~

- 2件目以降は同じ `$WORK` を使い、`run-2` のように実行識別子を変えて手順 1→2→観測→3 を繰り返します。手順 1 の出力が `[]` になれば、期待が決まった票はすべて着手済みまたは受領済みです。
- **止まった位置ごとの戻り先**: (a) 手順 0 の途中で止まった場合は同じ `$WORK` で手順 0 を再実行します（作成済みのファイルは上書きしません）。(b) 手順 1 や手順 2 の `os.replace` の前に止まった場合は、同じ `$WORK` で手順 1 から再開します（`observations.json` は `[]` または直前までの行を保つため、未保存の票が再発行されます）。(c) 手順 2 の `os.replace` の後（実行中）に止まって再開するときは、同じ `$WORK` で手順 1 を実行して未着手の次の票を取り出します。裏で動いていた観測が終わったら、その実行の `run`（例: `run-1`）で手順 3 を実行すれば、起動時の票に正しく紐付きます。
- **中断した実行や再観測のやり直し方**: 担当が落ちて `running` のまま止まった実行や、不一致で `return_to: "observe"` となった案をやり直すときは、元の観測ファイルの原本を別名で保全したうえで、やり直す行だけを渡す一覧から外して `--assign --observations` で再発行します。元の行を残したまま別の `run` の行を足すと `held`（保留）になります。

- **作業票に正解や手がかりを書かないのは、案件の作成者の責任です。** 道具が保証するのは `expect` の欄がないことだけで、文言は検査しません。現象・操作・観測先・ID・対象版のどこにも正解、言い換え、一部の値がないことを、発行した票を観測者へ渡す前に作成者が確かめます。
- 観測者は票に次の欄をすべて加えます。`run`（実行の識別子。空でない一行。半角空白は途中にだけ使え、タブ・全角空白・改行などの印字できない文字は使えません。`--target` も同じ形式です）、`state`（`running` か `observed`）、`observed`（観測した内容。空白だけでない文字列で、改行も使えます。サロゲート文字を含む文字列は拒否します。実行中は `null`）、`match` と `expect`（どちらも `null`）。別の判定者は `match` に真偽を、`expect` に判定に使った期待の原文を入れます。
- 提案のみ（`--observations` を渡さない場合）でも、各案の `execution` は期待未定を `undecided`、期待が決まっていて未実施の案を `pending` として区別します。結果の一覧を `--observations` に渡すと、各案を `undecided`（期待未定）、`pending`（未実施）、`running`（実行中）、`observed`（結果受領・未判定）、`matched`、`mismatch`、`held`（保留）に分けます。同じ内容の再送は1件と数え、同じ案を別々の実行が報告した場合や、観測・判定が食い違う場合は保留します。終わっていない案は `feedback` に残し、一致した案の操作は `feedback` から外します。結果の真正性は確かめません。記録も保存しないため、原本は呼出し側が保管します。
- 不一致（`match: false`）に限り、独立判定者は根拠があれば `return_to` を指定できます。実装の修正は `implementation`、設計の見直しは `design`、再観測は `observe` です。省略と `unknown` は不明を表し、文言から推測しません。同一判定に後から具体的な戻し先を補えます。具体的な指定同士が矛盾すれば `held` として照合し直します。古い期待に基づく指定は判定とともに破棄します。
- 判定用の `--json` の `feedback` で、不一致の `step`（戻し先）、`run`、`expect`（期待）、`observed`（観測内容）を対照します。保留（`held`）の `feedback` には、理由一覧 `hold_reasons`（`conflicting-runs`・`conflicting-observations`・`conflicting-verdicts`・`conflicting-return-to` の該当分）、矛盾した値だけの辞書 `conflicts`、`expect` を残します。試験案の `back` は導出時の分類です。例として、旧版の再送で更新されないはずの件数が増えても、原因を特定できるまでは `unknown` とします。
- **観測者には点検した作業票だけを渡します。** 期待と観測原文を含む判定結果は独立判定者と権限のある設計・結果管理担当に限定します。通常の標準出力（`--observations` の判定表示）にも観測原文・判定・戻し先が出力され、HTMLにも判定データが埋め込まれます。画面に見えない欄も含め、通常の標準出力・HTML・JSON の観測者への転送や公開を避け、入力段階で秘密・個人情報を除きます。
- 作業票の `definition` は、問いの期待の文言を除く案件の定義全体と、その票のID・現象・操作・観測先を鍵で要約した、票ごとの識別子です。流量や経路だけを変えたときも、定義版を据え置いたまま旧結果を見分けます。説明文や記載順の変更でも変わり、その場合は票を発行し直します。期待の文言だけを変えたときは変わりません。鍵がなければ、識別子から定義の内容を推測して確かめることはできません。鍵をなくすと、以前の票の結果は `other-test` になります。
- 行ごと除くのは、`target` が別の版の行（`other-target`）と、`definition` が今の票のどれとも違う行（`other-test`。変更前の案、選んでいない案件、期待未定に戻した案など）だけです。この2欄が欠けた行や形式の違う行、今の票の `definition` を持つのに他の欄が票と違う行や欠けた行が1行でもあれば、行番号を示して入力全体を拒否します。壊れた行が他の結果との食い違いを示している場合があるためです。
- 使わなかった結果は、理由ごとの件数を出力 JSON のトップレベル `ignored` に示します。全欄が同じ行の再送は1件と数え、どこかの欄が違う行は別に数えます。上の2種類のほかに `changed-expectation`（今と違う期待での判定）があり、判定だけを捨て、観測は未判定として残します。同じ実行を今の期待で判定し直した行を加えれば、その判定を使います。
- 終了値0は選択範囲での一致または工程計画のみ、1は相違、2は入力不備・設計の記入不足・指定した照合の未確認などです。`--observations` を渡さない場合、重点試験の案は未実施のまま残り、終了値には影響しません。渡した場合は、不一致があれば1、期待未定を含めて終わっていない案があれば2です。`--risk release` では3件とも運用指標・期間・切戻し条件が未記入となり2を返します。`--assign` の終了値は別の意味で、0は選んだ案件をすべて読み、票の一覧を出したこと、2は入力不備を示します。0でも、設計の検証や重点試験の一致は示しません。`--risk release` を付けた発行も、運用条件が未記入のまま0を返します。製品受入、運用開始、工程短縮の許可を出す機能はありません。

## どこを編集するか

| 記入先 | 内容と用途 |
| --- | --- |
| `plan` | [工程計画](../../docs/design/process.md)の深度、リスク、任意の追加・省略・統合・依存、設計判断。案件名は `title` から取得します |
| `rules`・`common`・`entries` | 同一対象版に必要な証拠、共有する条件、利用可能な経路と優先順です。候補判定までを扱います |
| `cases`・`plan.features` | 判定器とは別に固定した正常例と反例。機能を参照すると、同じモデルIDに対する受入例も[機能別定義](../../docs/design/features/F-026.json)から取得します |
| `model`・`events`・任意の `paced` | 1秒ごとの流入、処理能力と一時容量、障害条件、送信分散案。分散前後で各送信元の投入量を保ち、未発生分を先に送らないよう検査します |
| `review.goal` | 比較する平常条件 `event`、送信案 `direct` または `paced`、要求側で固定した量 `totalMB` と期間 `seconds`。期間内に同量が届き廃棄・残量とも0が今回の仮説です |
| `review.mandatory` | 設計が誤って制約を取り外しても検出できるよう、全経路で外せない条件を要求側から指定します |
| `review.requireExamples` | 省略可。例えば `F-026/AT-33` の例を参照必須とすると対象版の取り違えやIDの不一致で例を黙って落としません |
| `review.scope`・任意の `retry` | 逆照会には[事例集](incidents.json)の報告に登録したタグだけを使います。現行は `observer`、`invalid`、`late`、`retry` です。未登録の `overflow` や `pending` は予測からの照会で自動的に未照合として残ります。再送を比較するときは完全な分断と復旧を含む事象名を指定します |
| `review.questions`・`changes` | 残る疑問ごとに操作・期待・観測先を指定します。期待が未決なら空文字で03へ戻します。05または06だけを実行した場合も、未決の問いは `feedback` に残し、07の試験は生成しません。見直した内容を新しい定義版に記録します |

[変更テンプレート](../../docs/design/change.template.json)の `cases[].examples` は任意です。各例には `model`、`label`、種類とキーの組の配列 `facts`、期待する `ready` または `hold` を `expect` に置きます。例を追加しても既存の受入試験IDは増えません。要求や入力の意味が変わったときはカートリッジ版を進め、旧版の結果と区別します。

## 計画と実行を分ける

1. **05 シミュレーション**　経路と証拠、再送と版の切替、転送量を試します。旧版の遅着は意図的に入れた試験条件です。容量超過・終了時残量は流量計算から抽出します。計算値と実測は分けて残します。
2. **06 障害照会**　[登録済みの公開報告3件](incidents.json)を前向きと逆向きに照合します。共通点のある報告は候補です。残る条件差は `sources[].missing`、前例を確認できなかった現象は `unmatched`、照会範囲のうち予測に現れなかったタグは `uncovered` に残します。原因や発生確率は判定しません。05を外すときは `review.prior` に同じ `id`、`revision`、出典 `source`、各タグと観測内容の組 `signals` を用意します。記録の真正性は別に確かめます。
3. **07 テスト導出**　[試験生成器](derived_tests.py)は、条件表から期待を先に固定し、実装の結果と照合します。証拠と経路条件が合わせて10個までなら組合せを列挙します。それを超える場合は境界を最大64件と先頭16規則までの補足試験に絞り、結果に範囲を表示します。照会結果と個別の疑問は、操作・期待・観測先・差し戻し先を持つ重点試験案にします。
4. **08 反例の再現と上流への反映**　判定条件を一つ壊した複製と元の案を同じ期待で比較します。代表例で見逃した入力には試験IDを付けて返します。判定器と期待が同じ誤設計を共有する危険があるため、別に固定した代表例と必須条件、隔離先の照合を残します。差し戻し案を確認して該当する要求・設計・反例を更新し、同じ条件で再計算します。

## 06で照会できる範囲

現行の `uncovered` は、照会対象にした障害報告のタグのうち、予測に出なかったものです。空でも、モデルがすべての現象を表せる保証はありません。

[診断OSSとの照合](../../docs/design/process.md#モデルの網羅性を確かめる)は手順の設計までです。例えば、同じ件数の書き込みでも、同じDBで更新が重なる場合と別々のDBに書く場合を区別できるか調べます。現行の `review.scope` は障害報告のタグを選ぶ欄です。診断OSSの指標を指定する機能や自動収集は未実装です。[次の検証と引継ぎ](../../docs/design/handoff.md)を参照してください。

## 今回の見直しと再試行

同じ設計に対し、観測条件を追加して判定と試験を見直します。3例とも16部品を対象とし、配備と稼働観測は含めません。05〜07の結果、モデルの反例・回帰、限定した隔離試験を別々に確認します。

| 案件 | 見つかった不足 | 反映した判断と再試行 |
| --- | --- | --- |
| [UNHARNESS](packs/unharness.json) | 親の終了だけ未確認で、子の終了と枠がそろった欠陥を元の3例が見逃した | R-010、F-026、ST-008、AT-33で親子両方を明示。4例目に反例を追加し、同じ欠陥を検出。Linuxで親が残る場合も確認。実精算は未検証 |
| [CMS](packs/cms.json) | 2人で承認後の撤回時にどうするか未定。古い承認情報なら候補に残る | 仮の規則を公開直前に有効人数を再確認する形に変更。SQLiteで1名分を取り消すと、予定行は1行のまま再読込後は保留。送信処理の競合は未検証 |
| [映像結合サンプル](packs/media.json) | 30 MBを8秒間で扱う想定で初めの5秒に集中し、6 MBを廃棄 | 受け手の能力を変えず平常時を分散送信に変更し廃棄・残量0 MB。両系統3秒停止では廃棄8 MB、残量2 MB。再開時の未達・重複を試験案に追加。実納期は未計測 |

共通の見直しとして R-008・F-017・AT-22 に、予測から照会、重点検証、反例を使った再試行までを加えました。受入済みの製品機能を示すものではありません。

| 項目 | UNHARNESS | CMS | 映像結合サンプル |
| --- | ---: | ---: | ---: |
| 証拠と経路の組合せ | 256 | 256 | 256 |
| 旧版・別対象・重複・登録外の補足 | 8 | 5 | 8 |
| 期待と一致したモデル試験 | 264/264 | 261/261 | 264/264 |
| 代表例で意図的な欠陥を検出 | 見逃し → 検出 | 検出 → 検出 | 検出 → 検出 |
| 実環境で引き続き確かめる重点試験案 | 7 | 5 | 7 |

UNHARNESSでは、復旧後に同じ75 MBを再送したとき、一斉送信から15秒の分散に変えると、復旧後の廃棄量は80 MBから40 MBへ減り、滞留解消は15秒から25秒へ延びました。廃棄量には通常の転送も含みます。再送集中は2件の報告と部分一致しましたが、計測障害と不正な設定はこの流量モデルで再現していません。未解決の19件は観点の数で、19件の障害発生を意味しません。
