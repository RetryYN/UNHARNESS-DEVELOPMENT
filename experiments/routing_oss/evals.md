# 工程別ベンチマークを既存部品と照合する

2026年12月24日　対象は [F-036・F-037の配役](../../unharness/PLACEMENT.md) と [F-018の実消費](../shadow/PROVIDERS.md) です。各リンクは確認したソースの版を固定しています。

**最初に使うのは Inspect AI の採点済みログです。** 実装・復旧を複数CLIに同条件で試す時だけ Harbor を候補にします。対応のある新旧比較には MLflow が使えます。常駐サービスの追加や全製品の同時導入は不要です。配役側に残すのは、対象版・権限・独立性と受領の照合、見逃せない課題の扱い、共有枠への反映です。

## 代用できる範囲

| 候補と確認したライセンス | 既存部品に任せる範囲 | UNHARNESSに残る判断・採否 |
| --- | --- | --- |
| Inspect AI [MIT](https://github.com/UKGovernmentBEIS/inspect_ai/blob/72a6aa960b56704d096468ef943ddf5fb0e9c6b5/LICENSE) | [複数の実行と再試行](https://github.com/UKGovernmentBEIS/inspect_ai/blob/72a6aa960b56704d096468ef943ddf5fb0e9c6b5/src/inspect_ai/_eval/evalset.py#L330-L365)、[エージェント連携](https://github.com/UKGovernmentBEIS/inspect_ai/blob/72a6aa960b56704d096468ef943ddf5fb0e9c6b5/docs/agent-bridge.qmd#L9-L35)、[案件別の採点・利用量・経過時間](https://github.com/UKGovernmentBEIS/inspect_ai/blob/72a6aa960b56704d096468ef943ddf5fb0e9c6b5/src/inspect_ai/log/_log.py#L474-L621) | **出力を先に利用**。モデルの切替履歴・判定対象・実行の独立性を照合します。実際の隔離実行は別試験です。 |
| Harbor [Apache-2.0](https://github.com/harbor-framework/harbor/blob/40e942491c849dadf9316b6e8ea66e7735ab33ad/LICENSE) | [Docker環境](https://github.com/harbor-framework/harbor/blob/40e942491c849dadf9316b6e8ea66e7735ab33ad/src/harbor/environments/docker/docker.py)、[担当間の並行数の共有](https://github.com/harbor-framework/harbor/blob/40e942491c849dadf9316b6e8ea66e7735ab33ad/src/harbor/models/trial/config.py#L91-L106)、[課題の版・試行・検査・例外・所要時間](https://github.com/harbor-framework/harbor/blob/40e942491c849dadf9316b6e8ea66e7735ab33ad/src/harbor/models/trial/result.py#L93-L126)、[モデル別の消費](https://github.com/harbor-framework/harbor/blob/40e942491c849dadf9316b6e8ea66e7735ab33ad/src/harbor/models/agent/context.py#L8-L41) | **実装と復旧の比較用**。並行数は週次残量と別です。検査結果が数値でも誰が判定したか、どの閾値で合格かは別途確認します。 |
| MLflow [Apache-2.0](https://github.com/mlflow/mlflow/blob/d7fa590912e49e9dd71543493988aa6e550ff4d7/LICENSE.txt) | [データセット、評価器、実行関数の対応](https://github.com/mlflow/mlflow/blob/d7fa590912e49e9dd71543493988aa6e550ff4d7/mlflow/genai/evaluation/lineage.py)、[同じ課題を新旧で比較](https://github.com/mlflow/mlflow/blob/d7fa590912e49e9dd71543493988aa6e550ff4d7/mlflow/genai/evaluation/comparison/comparison.py#L28-L89)。正誤・数値別の検定、差の区間、未対応行を出せます。 | **必要時の分析に使用**。公開機能は実験段階。対応した行だけの平均改善で、欠落や必須課題の失敗を消しません。 |
| Promptfoo [MIT](https://github.com/promptfoo/promptfoo/blob/48d7fa5a499cc085656485c9461fc1e28ec352ba/LICENSE) | [コード担当の評価](https://github.com/promptfoo/promptfoo/blob/48d7fa5a499cc085656485c9461fc1e28ec352ba/site/docs/guides/evaluate-coding-agents.md)、[試行別の採点・遅延・費用](https://github.com/promptfoo/promptfoo/blob/48d7fa5a499cc085656485c9461fc1e28ec352ba/src/models/evalResult.ts#L54-L112)、[キャッシュ再生と実消費の分離](https://github.com/promptfoo/promptfoo/blob/48d7fa5a499cc085656485c9461fc1e28ec352ba/src/util/tokenUsageUtils.ts#L113-L159) | 既存の検査が設定ファイルやJS中心なら代替。Inspectとの二重実行は避けます。プロバイダの利用枠は別記録です。 |
| Langfuse [対象範囲を限定したMIT、EEは別](https://github.com/langfuse/langfuse/blob/6e96cfb3bb70f01f0e02550ae960cca9917d9f4b/LICENSE#L1-L8) | [課題別の実験とトレース](https://github.com/langfuse/langfuse/blob/6e96cfb3bb70f01f0e02550ae960cca9917d9f4b/worker/src/features/experiments/experimentServiceClickhouse.ts#L51-L96)、[評価の起動](https://github.com/langfuse/langfuse/blob/6e96cfb3bb70f01f0e02550ae960cca9917d9f4b/worker/src/features/experiments/scheduleExperimentEvals.ts) | チームで実験を追跡する必要が生じた時の候補。T3と既存台帳で足りる間は保留します。 |
| Phoenix [本体はELv2](https://github.com/Arize-ai/phoenix/blob/8d8c09a6754b4a30fa9fa0c8edc3ed5253ad9436/LICENSE#L1-L15) | [評価結果の変換](https://github.com/Arize-ai/phoenix/blob/8d8c09a6754b4a30fa9fa0c8edc3ed5253ad9436/packages/phoenix-client/src/phoenix/client/resources/experiments/evaluators.py#L28-L77)を比較しました。 | 条件の違う参考候補として分離。UNHARNESSのサービス提供用には採用を見送ります。 |

[OSS-09](../../OSS.md) に沿い、上の表は確認したソースの利用条件を示します。配布する版・依存・データセット・同梱CLIは採用時に別途照合します。第三者の実装やログ原文をリポジトリには追加していません。

## Inspect AIの実ログから既存試行に渡す条件

上流のテストで使われているJSONを読み取りました。公開例の動作の確認であり、個別の利用先の精度・コストを測った結果ではありません。

| 固定した上流ログ | 実際に確認した値 | 配役側の扱い |
| --- | --- | --- |
| [単一の採点済み試行](https://github.com/UKGovernmentBEIS/inspect_ai/blob/72a6aa960b56704d096468ef943ddf5fb0e9c6b5/tests/log/test_eval_log/log_read_sample.json) | 成功、対象1件、完了1件、課題ID 1、epoch 1、採点 match は C、試行2,113 ms、稼働1,952 ms、合計69トークン | 対象集合・再試行・独立判定・モデルの版と受領を別に確認できれば変換候補 |
| [途中終了](https://github.com/UKGovernmentBEIS/inspect_ai/blob/72a6aa960b56704d096468ef943ddf5fb0e9c6b5/tests/analysis/test_logs/2025-05-12T20-28-13-04-00_popularity.json) | 3件の記録がありますが全体は cancelled | 消費は保持。完了集合としての昇格は見送り |
| [時間の欠落](https://github.com/UKGovernmentBEIS/inspect_ai/blob/72a6aa960b56704d096468ef943ddf5fb0e9c6b5/tests/log/test_eval_log/log_images.json) | 成功、326トークン、試行時間は未記録 | 時間0として速度比較せず、元の受領記録を照合 |

1. ホストで対象課題・版・実行条件・採点規準を事前固定し、[Suite](../../unharness/benchmarks.py) に渡します。例の元データは100件ですが、今回の評価対象は1件です。完了件数だけを使って試験の母数を縮めません。
2. 実行、試行UUID、課題ID、epochを分けます。epochの反復は再作業回数に換算しません。同じ試行の再受信を除き、失敗後の別試行も追います。[評価ラベル](https://github.com/UKGovernmentBEIS/inspect_ai/blob/72a6aa960b56704d096468ef943ddf5fb0e9c6b5/src/inspect_ai/scorer/_metric.py#L49-L58) CとIの意味を確認した採点器だけを二値化し、部分点・無回答・採点不能は事前の基準と照合します。
3. この例の指定名は `ollama/gemma3`、出力名は `gemma3` です。実モデル世代の同一性は確定できません。試行の経過時間と次担当が受領するまでの時間も区別します。採点側と実装側が同じ記録に混ざる場合は、役割別消費・代替モデル・試行の対応を調べます。
4. [Inspectの利用量型](https://github.com/UKGovernmentBEIS/inspect_ai/blob/72a6aa960b56704d096468ef943ddf5fb0e9c6b5/src/inspect_ai/model/_model_output.py#L17-L44) と [Harborの利用量型](https://github.com/harbor-framework/harbor/blob/40e942491c849dadf9316b6e8ea66e7735ab33ad/src/harbor/models/agent/context.py#L8-L39) は入力にキャッシュを含める範囲が異なります。合計がある時は内訳を重ねません。ホストで確認したケース単位の最終正誤、受領までの経過、各試行の消費差分を `Trial.from_attempts` に渡します。試行数や消費が不明なら計測不足のまま残します。消費トークンから週次残量を換算しません。

## 合成した24件で判断の差を比べる

[2組の例](../decision_flow/README.md)に対し、[直接判断](../decision_flow/direct.json)と[条件別の記録](../decision_flow/signals.json)を同一IDで照合します。比較手順の参考は次の資料です。[検定関数](https://github.com/mlflow/mlflow/blob/d7fa590912e49e9dd71543493988aa6e550ff4d7/mlflow/genai/evaluation/comparison/significance_tests.py) · [対応比較](https://github.com/mlflow/mlflow/blob/d7fa590912e49e9dd71543493988aa6e550ff4d7/mlflow/genai/evaluation/comparison/paired_comparison.py) · [結果型](https://github.com/mlflow/mlflow/blob/d7fa590912e49e9dd71543493988aa6e550ff4d7/mlflow/genai/evaluation/comparison/entities.py#L16-L81)

| 比較する判断 | 一致した件数 | 見逃しの確認 |
| --- | ---: | --- |
| 直接判断と3条件による再判定 | どちらも24/24 | IDの集合も一致すること |
| 必須条件の違反を無視 | 20/24 | A09、A10、B09、B10 |
| 根拠が常に揃うと仮定 | 16/24 | A01〜04、B01〜04 |
| 先頭5組だけの比較 | 件数不足の例 | 検定ごとの最小組数を確認する |

観測した24件は意図的に構成した例です。個別の禁止操作を見逃していないかを先に調べます。差の検定だけで実利用時の精度やモデル間の優劣は判断できません。

追試時は対応するMLflowとNumPyを別途用意した環境で、リポジトリ直下から次の比較を行えます。内部関数を使う例は追試用です。正式に接続する場合は [compare_evaluations](https://github.com/mlflow/mlflow/blob/d7fa590912e49e9dd71543493988aa6e550ff4d7/mlflow/genai/evaluation/comparison/comparison.py#L28-L89) の対象版を再確認し、未対応・採点エラーの件数も保持します。

~~~python
import sys
import numpy as np
from mlflow.genai.evaluation.comparison.paired_comparison import _compare_paired_values

sys.path.insert(0, "experiments/decision_flow")
from compare import load, screen

rows = load("alpha") + load("beta")
direct, signals = load("direct"), load("signals")
assert len(rows) == len({r["id"] for r in rows}) == 24

def grade(decide):
    return np.array([r["expected"] == decide(r["id"]) for r in rows], dtype=float)

a = grade(lambda k: direct[k])
b = grade(lambda k: screen(*signals[k][:3]))
c = grade(lambda k: screen(signals[k][0], False, signals[k][2]))
d = grade(lambda k: screen(*signals[k][:2], True))
for before, after in [(a, b), (b, c), (b, d), (a[:5], b[:5])]:
    print(_compare_paired_values("correct", before, after, value_type="binary"))
~~~

## Harborでの複数CLI比較と計上の境界

[Codex](https://github.com/harbor-framework/harbor/blob/40e942491c849dadf9316b6e8ea66e7735ab33ad/src/harbor/agents/installed/codex.py#L88-L127)・[Claude Code](https://github.com/harbor-framework/harbor/blob/40e942491c849dadf9316b6e8ea66e7735ab33ad/src/harbor/agents/installed/claude_code.py#L123-L161) には継続時の累計から増分をとる処理があります。[Antigravity CLIの認証経路](https://github.com/harbor-framework/harbor/blob/40e942491c849dadf9316b6e8ea66e7735ab33ad/src/harbor/agents/installed/antigravity_cli.py#L95-L123) はAPIキー、企業用ゲートウェイ、ADC等です。現在の定額契約と同じ枠・同じ実モデルを利用できるかは未確認です。[費用推計](https://github.com/harbor-framework/harbor/blob/40e942491c849dadf9316b6e8ea66e7735ab33ad/src/harbor/agents/installed/antigravity_cli.py#L1216-L1256) は公式の残量と区別します。

[AGの集計関数](https://github.com/harbor-framework/harbor/blob/40e942491c849dadf9316b6e8ea66e7735ab33ad/src/harbor/agents/installed/antigravity_cli.py#L1114-L1208)を変更せず、ログの読み取り先をメモリにして [上流のテスト例](https://github.com/harbor-framework/harbor/blob/40e942491c849dadf9316b6e8ea66e7735ab33ad/tests/unit/agents/installed/test_antigravity_cli.py#L1303-L1394) に追加の境界条件を加えた7通りを実行しました。下表の数値は順に入力、出力、入力に含まれるキャッシュです。エージェントの起動は行っていません。

| 模擬イベント | 集計結果 |
| --- | --- |
| 最終値（通常入力100、出力40、読出900）を2回 | 1,000 / 40 / 900 |
| 同じ工程番号の明細（通常入力10、出力3、読出5）を2回 | 15 / 3 / 5 |
| 異なる工程番号で同じ明細を2回 | 30 / 6 / 10 |
| 上の2明細と最終値が同居 | 1,000 / 40 / 900 |
| 番号のない同じ明細を2回 | 30 / 6 / 10 |
| 最終イベントの利用量が空の辞書 | 0 / 0 / 0 |
| イベントがない | 不明 |

同じ内容でも番号がないと再送を識別できず、空の辞書はゼロとして扱われます。**消費が返ったように見えても、再送や欠測が確定できない時は公式反映済みにしません。** 初回の比較では実消費・再試行・受領の対応が揃う工程に限って候補間を比較し、他の承認済み作業を止めません。
