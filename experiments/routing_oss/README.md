# モデル更新・自動配役・週次枠の要件とOSSの突合

[配役と予算の現行試作](../../unharness/PLACEMENT.md) · [移植判断](../../OSS.md) · [ロードマップ](../../REQUIREMENTS.md#製品連携と共有枠)

**Rust製Agent Routerから工程別の候補を受け、Inspect AIの評価記録、既存のT3の利用枠とUNHARNESSの共有台帳で照合する構成を最初に試します。** AgentCompass-Routerは定額枠を見た配役の比較先です。候補を出す2つのルーターを同時に常駐させず、評価専用のツールを実行時の必須依存にしません。

比較対象は[工程別ルーター6件](routers.md)、[定額利用枠7件](limits.md)、[評価・比較6件](evals.md)、[配役と予算5件](budgets.md)の計24件です。Cyclesの仕様とサーバーは1候補、既存のT3は別枠。ELv2のPhoenixや一部商用範囲を持つ製品も含むので、24件全てを再配布可能なOSSとして数えません。既存の候補56件の採否、製品の独立受入数は据え置きます。

## 18の責務を誰が持つか

「外部」は既製ツールを必要な環境だけで使う候補、「接続」は仕様を照合してホスト側の変換や条件確認を加える範囲、「本体」は運用上の最終判断を残す範囲です。機能数やコード量の削減率を表すものではありません。

| # | 検証する責務 | 分担 | 使える部品と追加条件 |
| --- | --- | --- | --- |
| 1 | 同じ課題と設定で複数回評価 | 外部 | Inspect AI。通常比較に使い、課題版を先に固定 |
| 2 | 編集を伴う実案件の隔離、独立検査 | 外部 | Harbor。実装・復旧の比較で必要な場合のみ。実契約と同じ実行経路か別途確認 |
| 3 | 旧版と新版の同一課題での統計比較 | 外部 | MLflow。必須失敗の個別判定を維持 |
| 4 | 工程、推論設定、利用スキルに応じた候補生成 | 外部 | Agent Routerの出力。実行先の最終決定権は与えない |
| 5 | 複数期間の消費ペースの予測 | 外部 | TokensLeftの短期・週次予測を現行の単純推計と比較。実績不足時の扱いを確認 |
| 6 | 従量APIのリクエスト別費用計算 | 外部 | 既にある場合にLiteLLM。定額枠では不要 |
| 7 | 評価ログを試行と受領に対応付ける | 接続 | Inspect AI・Harbor。再試行、未取得、取消、キャッシュ再生と実消費を分離 |
| 8 | モデルの更新・同名の劣化を見分ける | 接続 | Agent Router・Orca Usage Governor。版・設定・工程ごとの標本と失敗原因を照合 |
| 9 | 上限到達を見越して候補を入れ替える | 接続 | AgentCompass-Router。開始待ち、完了見込み、作業の緊急度を反映 |
| 10 | 交代損失と同じ失敗の繰り返しを検知 | 接続 | vLLM Semantic Router・NVIDIA NeMo Switchyard。引継ぎと再検査を足し、環境障害を先に切り分け |
| 11 | 各契約の短期・週次・月次・モデル専用枠を取得 | 接続 | [T3の既存変換](../../unharness/t3_limits.py)で足りない場合だけ専用の読取先を検討 |
| 12 | 端末違い、別名、共用アカウント、回復予定を照合 | 接続 | Orca Usage Governor・quota-axi・AgentCompass-Router。別名と別枠の区別 |
| 13 | 再送、結果不明、事前確保、実消費、取消を管理 | 接続 | Agent Router・Cyclesを比較。操作IDと確定先を1つに限定 |
| 14 | 予算と品質の変化を進行中の担当へ通知 | 接続 | TokenOps・T3。予告と拒否を分け、機密情報を渡さない |
| 15 | 実モデル世代、課題、独立採点、次担当の受領を結び採否を決定 | 本体 | F-003・018・036。提示された経路や同系列の自己採点を承認としない |
| 16 | 送信権限・委任・独立性と予算を満たす経路だけ起動 | 本体 | F-029・037。推定で権限変更や自動課金を行わず、固定先・再開・既実行を確認 |
| 17 | 用途別に保護し、単位の違う複数の枠と実行機を同時確保 | 本体 | F-022・025。短期と週次、親の残回数、査読・復旧用の枠を同時に守る |
| 18 | 公式値にどの予約が反映されたか照合し、重複なく復旧 | 本体 | F-018・022・026。外部消費、遅着、通信断、旧期間、実行中の回復に対応 |

外部6、接続8、本体4です。本体4つにも既存の[評価](../../unharness/benchmarks.py)・[配役](../../unharness/placement.py)・[予約](../../unharness/allowance.py)・[担当交代](../../unharness/continuation.py)を使います。新規に4システムを作る計画ではありません。主な未実装は候補・実績の結合、実行直前の一括確定、実契約での反映確認です。

## 反例から設計に戻したこと

- **名目上安い候補への交代が損になる。** 合成入力で同品質の継続5ポイントと交代3ポイントを比較。引継ぎ・キャッシュ再作成・再検査に2.5ポイントを見込むと選択が継続に戻りました。見積りを手動で変えた試験です。実際の交代費用や自動推定の精度は未確認です。
- **同じ名前でも適性が変わる。** 推論量だけの変更、スキル版だけの変更で旧点数を使わず再評価へ戻しました。既存の経路制約キーに設定差を含めた時の結果です。入力元の実設定が欠けたら同一と仮定しません。
- **消費報告の重複は集計方法で逆方向にずれる。** [Harborの集計](evals.md)はステップ番号なしの再送で二重加算。[AgentCompassの担当単位の照合](budgets.md)は、同じ担当の別操作を1件にまとめる場合があります。UNHARNESSは同じ操作の再送をまとめ、別操作を保持します。
- **短期の好成績や有意差なしでは必須違反を消せない。** UTと本体の既存24例を再生。必須条件違反を無視すると2件の誤判定が発生しました。性能比較はMLflowへ分離し、必須事例は個別照合します。

## 採用までの順序

1. 比較用に固定した課題に対し外部候補と現行の選定を同じ入力で比較。工程別の正答、必須見逃し、誤停止、受領、再作業、消費、交代時間を記録します。評価に要した消費も分離して計上します。
2. 復旧試験では候補生成器を外しても委任済みの経路が継続し、未確認の選定案から操作が始まらないことを照合。CPU、常駐メモリ、起動時間、依存の数を比較し、既存の試作を置き換えるか決めます。
3. 連携試験では実契約の読取と2台からの予約を照合。単一の台帳で全枠を確定できない時に限り外部の予約サービスを追加比較します。サービスの障害や欠測を独自の日次制限へ変換しません。

## 手元で確認する

~~~sh
python3 -B -m unittest discover -s experiments/routing_oss
python3 -B experiments/routing_oss/probe.py /path/to/fixed-inputs
~~~

前者は外部依存なしの6試験。後者は以下の固定版ファイル、PyYAML、jsonschemaがある場合の任意追試です。固定版の元バイト列を用い、変更された入力では中断します。読み込む計算部分はAgentCompassの6関数と別名定数だけです。Inspect AIのJSONとCyclesの要求形式はデータとして照合します。外部への送信、実モデルの起動、実契約の利用はありません。

| 手元でのファイル名 | 固定した出典 |
| --- | --- |
| sample0.json | [Inspect AI 1](https://github.com/UKGovernmentBEIS/inspect_ai/blob/72a6aa960b56704d096468ef943ddf5fb0e9c6b5/tests/log/test_eval_log/log_read_sample.json) |
| sample1.json | [Inspect AI 2](https://github.com/UKGovernmentBEIS/inspect_ai/blob/72a6aa960b56704d096468ef943ddf5fb0e9c6b5/tests/analysis/test_logs/2025-05-12T20-28-13-04-00_popularity.json) |
| sample2.json | [Inspect AI 3](https://github.com/UKGovernmentBEIS/inspect_ai/blob/72a6aa960b56704d096468ef943ddf5fb0e9c6b5/tests/log/test_eval_log/log_images.json) |
| pools.py | [AgentCompass 枠](https://github.com/akiiwa-games/AgentCompass-Router/blob/fd5932cd08777fa9f7d75ece5e72676dd736cda5/skills/agent-compass/scripts/quota_pools.py) |
| rank.py | [AgentCompass 順位](https://github.com/akiiwa-games/AgentCompass-Router/blob/fd5932cd08777fa9f7d75ece5e72676dd736cda5/skills/agent-compass/scripts/candidate_ranking.py) |
| protocol.yaml | [Cycles OpenAPI](https://github.com/runcycles/cycles-protocol/blob/f32a1698fd5db429d7935e19d54c891efb54c40d/merged/cycles-openapi-protocol-merged.yaml) |

[Inspect AIの読取試作](inspect_log.py)は対象をJSON v2、単一試行・モデルイベント1件、採点matchの二値に絞りました。実ログ3件のうち、1件を2,113ms・69トークンとして照合し、中断・項目欠落の2件は採点比較から外しました。未採点の消費も元の台帳に残します。本番での入力差し替え防止、権限と出所の確認、複数試行の結合は未実証です。選んだ評価記録だけで自動昇格させません。
