# 編成ごとの模擬試行の記録

> 記録の仕様と判定表です。試験の入力はすべて合成で、実際の運用記録は含みません。

[入力例と試験](test_crew_events.py) は `python -B experiments/orchestration/test_crew_events.py` で実行できます。
実際の送信やモデル起動は行いません。編成や実行順から試行を推定せず、毎回別の `trial` を付けます。

1回の割当に1つの依頼IDを使い、再割当には新しいIDを付けます。[observe](crew_events.py) は
`trial`、ゴール版 `goal`、対象版 `version`、指揮世代 `generation`、依頼ID、担当を照合します。
時刻は時差付きのISO形式です。試行ごとに分けてから集計に渡せるよう、
仕事は `job`、依頼と回答は `request` に同じIDを入れます。

| 出来事 | 記録する内容 |
| --- | --- |
| `ready` | `eligible` に担当別の適格性を真偽値で記録。未記載は不明。空き状況とは区別する |
| `assigned`、`started`、`waiting`、`returned` | [measure](measure.py) の仕事の記録を使う。担当は `role`、待機理由は `reason`、返却には一意の `id` を付ける |
| `request` | `to` が宛先、`at` が送信時刻。担当が受領した証拠があれば `received_at` を添える |
| `reply` | 返却の受領時刻を `at` に記録。元の宛先 `to` と `closes` 内の依頼IDに加え、`return_id` で返却を特定。受領は検収合格を意味しない |

`inventory` は `begin` から `end` までの仕事の記録だけを既存の集計に渡します。
査読や保留などの記録はそのまま残し、着手や受領の代わりには使いません。
時刻の欠落・矛盾する重複は該当時刻とそれを使う所要秒数を `null` にし、前後関係の逆転はエラーにします。

## 次に何をしてよいか（`handover`）

`observe` は所要時間を測るもので、二重発注の判定には使いません。同じ記録が食い違うと不明（`null`）になり、
「起きていない」と区別できないためです。[handover](crew_events.py) は次の出来事を足して読みます。

| 出来事 | 記録する内容 |
| --- | --- |
| `stored` | 依頼を保存しただけで通知していない。`request`、`to` |
| `fetched` | 通知と別の経路で担当が依頼を取得した。`job`、`role` |
| `released` | 担当の停止を確かめた。`job`、`role`、時刻 `at`、空白でない停止の証拠 `proof`、残作業 `remaining`（空でない文字列の一覧） |
| `stored`/`request` の `continues` | 交代後の新しい依頼が引き継ぐ元の依頼ID |

| `action` | 意味 |
| --- | --- |
| `order` | この依頼の記録がない |
| `notify` | 同じ依頼IDを届け直す。新しい依頼は作らない（未取得か不明の時） |
| `wait` | 担当が持っている可能性がある。担当ごとに、受領・着手・取得・送信のすべてより後の停止と残作業がそろうまで交代しない |
| `reassign` | `remaining` だけを、`continues` を付けた新しい依頼で引き継ぐ |
| `moved` | 引継ぎ先がある。元の依頼は再発注しない。元から遅れて届いた返却は `returns` に残す |
| `collect` | 返却がある。受け取りを先に行う |
| `check` | 要照合。記録の依頼・担当を特定できない、または返却と受領の返信が対応しない。受領済みとも未着手とも扱わない |
| `done` | 同じ担当の返却と返信（返却ID・宛先・依頼ID）がそろう受領済み。`ignored` は遅着の返却、`moved` があれば引継ぎ先を止める |

### 項目ごとの判定

`done` と `reassign` は、必要な項目がすべて「一致」の時だけです。[試験](test_crew_events.py) はこの表の全マスを読んで実行します。
範囲（`trial`・`goal`・`version`）以外の行は、範囲がそろった記録が前提です。受領（`done`）の行は、依頼・返却・返信がそろった状態の1項目を変えます。交代（`reassign`）の行は、受領された依頼と停止の記録の1項目を変えます。

| 場面: 項目 | 一致 | 不一致 | 欠落 | 空白 | 矛盾 |
| --- | --- | --- | --- | --- | --- |
| done: 担当 | done | collect | check | check | check |
| done: 宛先 | done | collect | check | check | check |
| done: 依頼ID | done | collect | check | check | check |
| done: 返却ID | done | check | check | check | check |
| done: 時刻 | done | check | check | check | check |
| reassign: 担当 | reassign | wait | check | check | check |
| reassign: 宛先 | reassign | wait | check | check | check |
| reassign: 依頼ID | reassign | wait | check | check | check |
| reassign: 返却ID | — | — | — | — | — |
| reassign: 時刻 | reassign | wait | wait | wait | wait |
| done: 範囲 | done | collect | check | check | — |
| reassign: 範囲 | reassign | wait | check | check | — |

| 項目 | 見る欄 | 不一致・矛盾の例 |
| --- | --- | --- |
| 範囲 | すべての記録の `trial`・`goal`・`version` | 別の値。別の試行・版の記録として読まない |
| 担当 | 着手・取得・返却・停止の `role` | 別の担当。`to` が別の担当を指す |
| 宛先 | 依頼・返信の `to` | 別の担当。`role` が別の担当を指す |
| 依頼ID | 依頼・返信は `request`、ほかは `job` | 別の依頼。もう一方の欄が別の依頼を指す |
| 返却ID | 返却の `id` と返信の `return_id` | 返却のないID。同じIDを2人が返している |
| 時刻 | 返信は返却以後、停止は依頼・受領・着手より後 | 前後が逆。同じ返却への別の返信が返却より前、停止より後の着手 |

依頼ID・担当・宛先を特定できない記録は、除かずに「不明」として扱います（`check`）。
範囲の欄が欠けていて、ほかの範囲の値に不一致がなく、対象の依頼を `job`・`request`・`continues` で指す記録も同じです。
送信の時刻は受領の確定に使わず、時系列の異常は判定しません（別経路の取得や同じIDの再通知があるためです）。

指揮の世代をまたいで読みます。これは読んだ時点の判定で、予約ではありません。実行の前に最新の世代・受領・引継ぎ先・停止を確かめ直します。
返却を受け付けるかの判定、停止の証拠の真偽、送信はしません。
