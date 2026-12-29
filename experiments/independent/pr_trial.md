# PR の検査と査読交代を同じ版で扱う

合成の3件 A、B、C を順に並べます。Aの受理後、Bが外れる場合とCだけが外れる場合を比べ、対象版と下流に必要な検査だけを更新します。

[pr_trial.py](pr_trial.py) · [pr_check.md](pr_check.md) · [pr_recovery.py](pr_recovery.py)

## 試験手順

1. 独立に取得した必須一覧と実行結果を照合します。ID の差し替え、重複、省略、前回の結果、別の列での起動を投入します。
2. 個別の全検査と先読みの資源上限を揃えます。Bが外れたらCを受理済みのAから作り直し、依存と統合試験の組を保持します。Cだけが外れたときにA・Bを再発行しません。
3. 査読を交代させ、対象と検査結果をそれぞれ一つだけ変更します。割当時、提出時、受領時に照合し直し、前任の結果を流用しない条件を試します。

リポジトリのルートから実行します。

~~~sh
python3 -B -m unittest discover -s experiments/independent/ -p 'test_pr_trial.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_pr_check.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_pr_assign.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_pr_order.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_pr_process.py'
node --test experiments/independent/pr_replay.test.ts
~~~

## 判定

全体の分母には保留を含めます。破棄した先読みも不具合の検出と消費を残し、割当の全列から実報告が揃わなければ受領しません。再送で受領数が増えないことを確認します。

この試行は GitHub で PR を作成したり、実際の合流を承認したりしません。作業木を失う場合は[査読中断の試験](review_stop.md)を参照してください。

## 先読みが無効になる例

同じ基点でA、B、Cを準備します。Aを先に取り込み、BとCを含む予定の内容を検査中に、Bを取り下げます。Cが単独でも取り込めるか再計算し、必要な試験の集合、対象の内容、以前の検査結果を照合します。以前の合格が別の組合せに属するなら、該当する検査の再実行が必要です。

この時点で担当を交代する試行も作ります。交代前に書き込んだ作業を保存し、交代後の査読に旧担当の遅い返答が混ざらないことを確認します。費やした時間を集計するときには、無効になった先読みと、そこで早く見つかった不具合を両方残します。
