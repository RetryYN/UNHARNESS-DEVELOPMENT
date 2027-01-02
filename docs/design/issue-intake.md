# Issueの受け付けと合流順

[一覧の生成](../../tools/issue_intake.py)はGitHubと手元のGit履歴を読み、JSONを標準出力へ返す。Issueの受領、起動、投稿、合流は行わない。リポジトリのルートで実行する。

~~~sh
python -B tools/issue_intake.py docs/design/examples/ordering.json --snapshot docs/design/examples/ordering.json
python -B tools/issue_intake.py policy.json --previous previous.json --report report.json
python -B tools/issue_intake.py policy.json --state intake.sqlite3 --report report.json
python -B tools/issue_intake.py policy.json --state intake.sqlite3 --accept RECEIPT
python -B tools/test_issue_intake.py
~~~

出力の保管と渡し直しを任せるときは、`--previous` の代わりに `--state` でリポジトリの外の保存先を指定する。照会に成功すると `receipt` が付く。`detected` を受付の台帳に記録した後で `--accept` にその値を渡すと、次回の比較元が進む。渡さなければ、出力を失っても次回に同じ差分をもう一度返すので、受付側はIssue番号と `digest` で重複を除く。差分が0件なら自動で進む。より新しい出力がある場合や照会中に比較元が変わった場合は、進めずに終了値1を返す。照会中に別の照会が内容の違う未受理の出力を保存した場合も、どちらが新しいか決められないので、後から保存しようとした側を終了値1で断り、先に保存した出力を残す。断られた側は `receipt` のない出力を使わず、もう一度照会する。未受理の差分はそこで再び返る。保存先が壊れているか、別のリポジトリや別用途のものなら、終了値1で内容を変えない。ファイルがない場合と、0バイトか識別値も中身もないSQLiteファイルの場合は新しい保存先になる。新しい保存先では全件を新規として返す。計測記録は `--accept` を待たずに引き継ぐ。

1行目は[固定例](examples/ordering.json)の再生。2〜3行目は権限のある接続先を設定した場合だけ行う実照会。4行目は通信しない。ローカルの確認では省く。初回は `--previous` を省く。前回の成功出力を別名で保管し、終了値1なら更新しない。終了値1の出力（PR照合だけの失敗を含む）を `--previous` に渡すと、差分と確認位置を返さず未確認・終了値1になるので、直前の成功出力を渡し直す。動作確認用の固定例は架空の判断だけを収録しているので、実運用には現在の方針と証拠を渡す。

照会に失敗した一覧の原因と次の行動は、Issueなら `reason`、Open PRと本線なら `integration.reason` に出る。`gh` の認証・権限・回数制限・通信・期限、ページの不足、照会中の変化、予定外の応答を区別し、区別できないときは「原因不明」と例外の型だけを示す。`gh` のエラー文や応答の本文は載せない。出力は端末の文字コードによらずUTF-8になる。保存するときは、文字コードを変換しないリダイレクトを使う（Windows PowerShell 5.1の `>` は変換する）。

## 待ち時間の起点

- 実照会の成功出力を毎回別名で保存し、次回の `--previous` に渡す。`integration.pulls[].ready_since_ms` は、計測処理が現行の基準・対象・予定ツリー、独立査読、必須検査を含む全条件の成立を初めて確認した時刻（Unixミリ秒）。一覧が ready でもCI合格が0件なら起点は「不明」のまま。通知が遅れると実際の成立より遅い。査読日時やCI終了日時で補わない。
- 本番ワークフロー（`.github/workflows/design.yml`・`.github/workflows/pr-regression.yml`・`.github/ci.py`）の必須 CI 照合と台帳検証から `--report` を作るときは、読取り専用の `tools/pr_report.py <owner/repo> <台帳ディレクトリ> [--pr N ...] [--out <リポジトリ外のreport.json>]` を使う。台帳ディレクトリはリポジトリの中を避ける（上位フォルダなど外側は `merge_evidence.py` と同様に許可）。`--out` はリポジトリの中と台帳ディレクトリの両方を避け、Windows の別表記パスも含めて拒否する。照合対象の 3 ファイルは Git blob SHA-1 で固定し、`base`・`head`・合流予定ツリーで不一致や欠落があれば合格にせず `workflow_drift` と標準エラー警告を出す（`issue_intake.py` は保留、`current_state.py` は警告行を表示）。ツリーの取得失敗や `truncated` 応答は `workflow_drift` に混ぜず、再取得を案内する。共通の取得（`main` の先端 2 回・Open PR 一覧・`main` のワークフローツリー）が失敗した場合は報告全体を終了値 1 で中止し、`--out` 指定時は明示的な失敗報告（`{"status": "error", "reason": ..., "pulls": []}`）で上書きする。そのため古い `ready` 報告が誤って残って新しい `ready_since_ms` が付くことはなく、`issue_intake.py` は `timing_status="未確認"` で直前の正常な `timing` を保持する。各 PR 固有の取得失敗はその PR だけを保留にする。Actions の照合と台帳の最終照合は `merge_evidence.py`（`observe_actions`・`workflow_runs`・`actions_rows`・`is_valid_approval`・`main_head`・`verify_journal`）を再利用し、未知のワークフロー、別の `head`/`base`、およびジョブ・段の結論と Node 件数に現れる skip は通さない（Python `unittest` の skip 件数は `.github/ci.py` が出力しないため検出対象外）。第 2 段階の確認後も、各 PR の最終読取り・`main` の再読取り・台帳バイト列の最終確認より後に起きた変化はスナップショット外であり、`timing.history` に一度記録された時刻は遡って訂正されない。合流直前の再照合と GitHub の保護設定は引き続き必要。
- `timing.history` にPR番号と3つのSHAごとの成立時刻 `at` を残し、`current` には連続して成立している分だけを載せる。版が変わった場合や条件が外れた後は、新しい検査報告で改めて記録する。再生・時刻の欠落や逆転・照会不能では新しい成立を記録しない。失敗出力も別に保管し、観測に空白があった区間は連続性を保証しない。通知のない間に起きて元に戻った変更は検出できない。
- 着手は既存の `instruction_watch.py --started` に担当側の実行記録（操作ID・作業・担当・時差付き時刻）だけを転記する。受領に結び付いた先頭の着手を `instructions[].tasks` の各作業の `started` と `receipt_to_start_ms` で測る。未記録のとき両方とも null で、`started_display` は「不明」。発行・割当から推定しない。記録の真正性は転記担当が確認する。
- 時刻は計測用で、承認や合流の権限を与えない。計測単独のエラーは終了値を変えない。前回の計測記録が壊れて `timing.status` が「未確認」になった場合は、直前の正常な出力を `--previous` に渡す。今回の計算途中で失敗した場合は `integration.timing_status` が「未確認」となり、全件の表示は「不明」だが、検証済みの前回の `timing` を保持するので次回に引き継げる。

## 受付

- GitHubのIssues APIにはPRも含まれる。閉じたものを含めて全ページを読み、1から最新番号までの連続性と重複、別に読んだOpen PR一覧との一致を調べる。並べ直して2回の結果を比較する。不完全なページ・末尾と取得中の変化は未確認とし、その一覧の差分を返さない。前回より日時の古いIssueや不正な行は `invalid_issues` に分ける。Issue取得に失敗しても、2回とも取得できて一致するOpen PRと本線の照合は続ける。
- `gaps` は番号の抜け、`disappeared` は前回あったIssueの消失、`unknown_gaps` は根拠未確認の番号。未確認なら終了値1。ほかのIssueの `detected` と `watch_args` は使えるが、一覧全体の変更なしとは扱わない。欠番だけでPRの合流順を止めない。
- 削除・移管を原記録で確認したら、進行役が方針ファイルに次の形式で番号・根拠URL・確認者・確認時刻を残す。例の値は実際の記録に置き換える。番号だけの登録や前回も抜けていたという理由では既知にしない。ツールは形式を検査し、リンク先の内容と確認者の権限は進行役が照合する。欠番が一度に10万件を超えた場合は大きな配列を作らず、受付全体を未確認にする。

~~~json
{"known_gaps":{"5":{"url":"https://example.org/records/5","by":"担当者","at":"2026-12-28T12:00:00+09:00"}}}
~~~

- `detected` は新規、更新、再開の差分。初回は既存分も新規として出す。題名・本文・コメント数・投稿者は要約値だけを保存する。巡回の間に閉じて再開した場合など、中間の出来事がすべて分かるわけではない。
- `watch_args` は全IssueのURLを [指示の巡回](../../tools/instruction_watch.py) の引数にしたもの。変更のないURLも残すので、同じ秒のコメント編集も元の巡回で照合できる。検出だけでは権限を認めない。既存の進行役が下記のように引数を渡す。以前の監視先も残し、同じURLの二重登録を避ける。既存の指示台帳から監視先を黙って外さない。欠番を既知にしても、巡回側の取得失敗や旧指示の効力を変更しない。

~~~python
# host_args には --source を入れず、従来のURLを previous_urls にまとめる。
urls = dict.fromkeys([*previous_urls, *result["watch_args"][1::2]])
sources = [part for url in urls for part in ("--source", url)]
argv = [sys.executable, "-B", "tools/instruction_watch.py", *host_args, *sources]
~~~

参照、版、観測番号、決定者、範囲を進行役が照合し、受領後の選定と実際の着手は従来の台帳で別に記録する。URLの自動追加により巡回の読取り量は増える。受付の `gh_calls` はCLIの呼出し数、`api_pages` は成功時の応答ページ数。全件とOpen PRが各1ページなら、基準枝・全件・末尾・Open PRを2回で8ページ。指示の本文とコメントの取得、PRの検査は別。

## 合流順

`policy.json` には固定例の `repo` と `rules` を使う。番号と完全な対象SHAを照合し、個別候補を `candidate`、元PRを `source` と統合先番号 `into`、提案と見送りを `proposal` と再開条件 `resume` で示す。先行PRは `before` に番号と必要なSHAを書く。操作別の保留は任意の `holds` にPR番号をキーとして渡す。質問や解除の判断はここではしない。

- 全Open PRから親を追い、本線直下、子孫、別系統、付替え待ち、循環を区別する。循環の当事者は `cycle`、上流の循環を待つ子孫は `blocked-by-cycle`。親が見つからず明記された先行版がすべて本線に入っていれば付替え待ちとする。元PRは統合候補にそのSHAがある場合だけ元PRに数える。取込みはGitの祖先関係で調べ、履歴不足なら `in_main: null`。同じ差分の別コミットやsquashは検出しない。
- 取込み元（`source`）の行を先に検証する。取込み先（`into`）は現行版の `candidate` に限り、多段や循環は未確認とする。検証済みの元PRを受け側がGit履歴上で含む時だけ、その元PRの単独合流を待たない。子の付替えは必要。元PRの操作別保留や明示的な `before` との矛盾は、検査報告がなくても受け側を保留する。
- 受け側の `sources` に元PR番号と査読判定を示す。元PRの差戻し・撤回だけでは受け側を止めない。受け側の全差分を対象にした独立査読が必要。
- `pr_report.py`（本番ワークフロー用）または `pr_check.py --json`（合成ワークフロー試験用）の信頼できる出力を `--report` に渡す。実装への依存はなく、未指定でも一覧は出せる。`missing`、`extra`、`outdated` は収集結果の不足、余分、版などの不一致。対象PRの更新より古い報告、基準・対象・Draftの相違は合格に使わない。予定ツリー、検査、独立判定は報告側の記録を使う。自由文から採否を推測しない。別途 `evidence` に記録した同じ基準・対象の差戻しや撤回は合格を止める。保存時のCI一覧は更新日時も一致する時だけ補足表示し、合格には使わない。
- 査読記録の短縮SHAは手元のGitで一意に解決し、対象の完全SHAと照合する。未取得・曖昧・不一致なら該当PRを保留する。別記の否定判定は `reject`・`rejected`・`withdrawn` を受け付け、未知の判定、自己参照、不正な再開条件は未確認とする。番号を識別できない行は `invalid_rows` に配列内の位置（0始まり）を、Issue一覧とOpen PR応答の片方だけでOpenの番号は `missing_pulls` に残す。これらがあれば終了値1。リポジトリや基準SHAなど全体に共通の入力を照合できない場合は、合流順全体が未確認になる。
- `counts` は区分ごとの件数、`ready` は一覧上の待ちがない件数。各行の `next` に担当と再開条件がある。Draft解除だけで合格にはならない。取得後の撤回・検査の再実行は自動追跡しないため、実行直前に進行役が再照合する。

## 固定例の比較

[再生例](examples/ordering.json)は架空の案件です。取り込み元9件と受け側などの個別候補9件、提案2件の規則を20件の変更に照合します。Issue本文や実際の承認履歴を収録していません。変更番号はこの例の中でだけ使います。

元の変更を取り込んでも、受け側の版に対する判定は別に必要です。規則の対象版が違う場合、候補同士の参照が循環する場合、受領が不足する場合も[試験](../../tools/test_issue_intake.py)で確かめられます。
