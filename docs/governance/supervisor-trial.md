# 段階2の隔離運転

[自己適用の測り方](self-application.md#連続した自己適用を測る)に沿い、[Issue #14](https://github.com/RetryYN/UNHARNESS-DEVELOPMENT/issues/14) の前に、許可済みの作業を継続して配れるかを試します。接続済みの専用ホストで実行し、本番のアカウント、実顧客のデータ、配備権限を持ち込みません。

## 残作業と実行を分ける

`python3 -B tools/supervisor_plan.py HOST.json --phase 2` は [ホスト制御の入力](../../tools/development.py) の `board` と `free`、ロードマップの実装順から前提を含む残作業を再計算します。`remaining` はボード上で未完の機能、`unplanned` は対応する作業が見つからない機能です。`proposals` には前提と受入試験を含めます。ボードの完了は合流や受入の証明にはなりません。

`--pr OWNER/REPO 番号 BASE HEAD` を追加すると GitHub CLI で該当版の実行元と CI の結果を読みます。両方の版は省略しない Git の識別子です。失敗したジョブは `investigate`、計測中や不一致は `check_ci`、判定不能は `unavailable`、対象の変更は `refresh` です。下書きでも失敗を調査できます。両方の検査が成功した公開 PR は[独立査読と合流判定](review-records.md#合流時の照合)へ回します。外部への書き込みは行いません。

## 許可済みの工程を供給する

[進行役の接続手順](development.md#進行役の接続手順)に従い、採用済みの版の `tools` と `unharness` をホストの Python モジュール検索パスに含めます。前者から `development_supervisor`、後者から `gui_relay` を読み込みます。候補の作業木を検索先に追加しません。

1. 信頼されたホストで依頼の版、作業先、工程ごとの委任、受領時計の起点を固定します。別々に書く作業には独立したクローンを用意します。対象の GUI 担当と検証済みの接続を登録し、ホストに管理下の入力ファイルを設定します。
2. [Permit](../../tools/development_supervisor.py) を操作ごとに登録します。`request`、`run`、`step`、`question`、`deadline` と、審査済みの接続と同じ作業に対する配置候補の組 `routes` を使います。作業者が書ける場所に許可一覧や判定の原本を置きません。任意の作業提案、ログ、PR の文字列を実行命令として受け付けません。
3. 専用ホストで次の巡回を実行します。`stop` はホストの停止イベントです。許可の見直しはホストが行い、変更時は該当する項目を差し替えるか取り下げます。予約後の撤回は元のホストの委任・検証情報にも反映します。

```python
from development_supervisor import serve

for tick in serve(host, source, permits, stop, interval=30):
    record(tick)
```

`source` は委任された送信元の接続です。`permits` は操作 ID をキーとするホスト管理の辞書、`record` は運用側が用意する非公開の記録先です。`roadmap` はボードに基づく見通しです。新規予約は `scheduled` の `state` が `reserved` の項目だけです。再接続時は同じ台帳を開き、旧担当の停止が確認できない仕事を再発行しません。`development.py --watch` は表示専用のままです。

CI 失敗の調査には `scope` の許可に `Incident(repository, number, base, head, workflow, job)` を結び付けます。照合に失敗したら該当する調査だけ保留します。原因が判明したら既存の差戻し手順で修正と再検査を選び、新版について独立判定をやり直します。失敗を根拠に書き込み権限を増やしません。

## 記録を採点する

`python3 -B tools/supervisor_metrics.py PLAN.json OBSERVATIONS.json` は[合成例](../../tools/test_supervisor_metrics.py)と同じ形式の確認済み記録を読みます。対象3件、構成、受け手を開始前に固定します。時刻は同一の時計によるミリ秒です。`windows` は重ならない観測区間で、`eligible` は独立作業と適任者の一対一の対応、`running` は実際に着手して動いている作業です。未観測の時間や並列機会がない場合を区別します。

- `eligible` のキーと `running` の各要素には計画の `changes[].id` と同じ作業 ID を使います。各作業の着手から完了までと、その作業が実際に動いた区間の重なりをミリ秒で合計します。区間の終端は含めません。`active_ms` が 0 なら、予約、別件の稼働、完了後の活動があっても無介入完了に数えません。並列機会がない逐次実行でも採点できます。
- 記録担当は成果のコミット `head` とそのルートツリー `tree` を Git の原本で確認し、`checked`、`reviewed`、`completed`、`received` の各イベントに両方を小文字の40桁で記録します。いずれかが欠ける旧記録は、原本で補えるまで未確認です。着手時の基点は共通でも構いません。別の作業で成果のコミットまたはツリーが重複した場合は該当する全件を成功から外し、予定の分母は3件に保ちます。同一イベントの再送は1回分です。

重複の照合には、完了前はその作業で最後に検査を通った成果を使います。再検査で版が変われば旧版を外し、検査に失敗したら次の合格まで候補を取り下げます。完了後は完了時の成果を固定します。受領記録が壊れたり欠けたりしても、同じ成果をほかの作業の成功として数えません。

`trial` は隔離試行、`live` は実運用です。出所、工程の世代、介入記録の完全性と実際の独立性は記録担当が原本で確認します。実運用の3件すべてで催促や手動復旧がなく、版の一致した検査、独立判定、受領を確認できたかを追います。交代から再開までは別に測ります。

## 再現と停止

```sh
python3 -B -m unittest discover -s tools -p 'test_supervisor_*.py'
python3 -B -m unittest discover -s tools -p test_development_supervisor.py
```

実 Git と SQLite を使う合成試験は、3件の調査の並列予約・受領、巡回を開き直した場合の重複防止、別試行での受領後の次工程を確認します。終了した外部セッションを自動起動する機能や、実際の変更3件を完遂した証拠は含みません。停止時は `stop.set()` で新規巡回を止め、予約済みの操作を台帳で照合します。実行中の作業は元のホストで状態を確認し、従来の個別依頼へ戻せます。
