# 工程別の配役を既存ルーターに任せられる範囲

2026年12月24日。各リンクは比較したコミットです。[現在の配役と共有予約](../../unharness/PLACEMENT.md)の F-003・018・022・025・036・037 と照合しました。**最初の比較対象は Rust 製の Agent Router です。** 配役案を受け取り、同じ評価記録から作った既存案と並べて検証できます。試行中にモデルの切替や起動は行いません。

## 1. 候補の役割と適用条件

| 固定版・ルートのライセンス | 既にある機能 | UNHARNESSでの採否と制限 |
| --- | --- | --- |
| [Agent Router](https://github.com/FlorianBruniaux/agent-router/tree/c16a15b3134970e4e4dffb71a1943bf457fd2c58) · [Apache-2.0](https://github.com/FlorianBruniaux/agent-router/blob/c16a15b3134970e4e4dffb71a1943bf457fd2c58/LICENSE.md) | [制約確認と候補の順位付け](https://github.com/FlorianBruniaux/agent-router/blob/c16a15b3134970e4e4dffb71a1943bf457fd2c58/crates/router-policy/src/route.rs#L108-L178)、[推論の強さとホストの対応可否](https://github.com/FlorianBruniaux/agent-router/blob/c16a15b3134970e4e4dffb71a1943bf457fd2c58/crates/router-policy/src/constraint.rs#L100-L148)、[検証済みの成功率低下](https://github.com/FlorianBruniaux/agent-router/blob/c16a15b3134970e4e4dffb71a1943bf457fd2c58/crates/router-feedback/src/learning.rs#L305-L354)、[採用した変更あたりの費用](https://github.com/FlorianBruniaux/agent-router/blob/c16a15b3134970e4e4dffb71a1943bf457fd2c58/crates/router-feedback/src/accepted_changes.rs#L588-L626) | まず開発用の外部比較。工程とモデルの組合せ探索、劣化検知、費用比較の新規開発を保留します。劣化検知は方針のハッシュごとなので実モデル・工程・評価条件別の切り分けが必要です。[別の提供元かの判定](https://github.com/FlorianBruniaux/agent-router/blob/c16a15b3134970e4e4dffb71a1943bf457fd2c58/crates/router-policy/src/review_separation.rs#L1-L8)は申告名が違っても実体が同じ場合を判別できません。 |
| [NVIDIA NeMo Switchyard](https://github.com/NVIDIA-NeMo/Switchyard/tree/718e0ef1efcce6eeec84948c45bd72705d3bf3a0) · [Apache-2.0](https://github.com/NVIDIA-NeMo/Switchyard/blob/718e0ef1efcce6eeec84948c45bd72705d3bf3a0/LICENSE) | Rust の [Stage Router](https://github.com/NVIDIA-NeMo/Switchyard/blob/718e0ef1efcce6eeec84948c45bd72705d3bf3a0/crates/libsy/src/algorithms/stage.rs#L4-L14) と [判定軸](https://github.com/NVIDIA-NeMo/Switchyard/blob/718e0ef1efcce6eeec84948c45bd72705d3bf3a0/crates/libsy/src/algorithms/util/stage.rs#L6-L18)。直近のエラー、空回り、探索と編集の状況から高能力側・効率側を提案。[助言回数の一括確認と確保](https://github.com/NVIDIA-NeMo/Switchyard/blob/718e0ef1efcce6eeec84948c45bd72705d3bf3a0/crates/libsy/src/algorithms/advisor_gate/budget.rs#L53-L90)もあります。 | 挙動を参照。開発中に同じ失敗を繰り返す場合の再診断に使えます。ここでの段階は各ターンの作業傾向です。要件定義や査読といった正式な工程や、独立した正解との一致は別途確認します。追加の判定モデルを使う場合はその消費も対象です。 |
| [OpenJiuwen model-router](https://github.com/openJiuwen-ai/model-router/tree/dd68ef0ad283efcd8de9f6585a5ed13187a3ffd2) · [Apache-2.0](https://github.com/openJiuwen-ai/model-router/blob/dd68ef0ad283efcd8de9f6585a5ed13187a3ffd2/LICENSE) | [Rustの選定と結果報告の分離](https://github.com/openJiuwen-ai/model-router/blob/dd68ef0ad283efcd8de9f6585a5ed13187a3ffd2/crates/runtime/src/router.rs#L119-L175)。Python 側の [過去の類似作業からの補正](https://github.com/openJiuwen-ai/model-router/blob/dd68ef0ad283efcd8de9f6585a5ed13187a3ffd2/python/openjiuwen/x_router/bandit.py#L1-L21) は近傍の数、現候補の実績、差の大きさを見ます。[費用欠測の扱い](https://github.com/openJiuwen-ai/model-router/blob/dd68ef0ad283efcd8de9f6585a5ed13187a3ffd2/python/openjiuwen/x_router/bandit.py#L140-L161)も明示されています。 | 履歴を使った順位補正の比較先。似た作業の報酬だけで必須課題を免除しません。選択IDはプロセス間の一意性・重複排除を保証しないため、UNHARNESSの操作IDと試行の対応が必要です。 |
| [vLLM Semantic Router](https://github.com/vllm-project/semantic-router/tree/6d5b26617284290a0f927bb68c5ae2fb94c50201) · [Apache-2.0](https://github.com/vllm-project/semantic-router/blob/6d5b26617284290a0f927bb68c5ae2fb94c50201/LICENSE) | [候補ごとの能力・入力上限](https://github.com/vllm-project/semantic-router/blob/6d5b26617284290a0f927bb68c5ae2fb94c50201/src/semantic-router/pkg/extproc/router_learning_gate_constraints.go#L9-L48)、[履歴を変更しない試算](https://github.com/vllm-project/semantic-router/blob/6d5b26617284290a0f927bb68c5ae2fb94c50201/src/semantic-router/pkg/extproc/router_learning_preview.go#L19-L35)、[キャッシュを書き直す費用と残りターンの節約比較](https://github.com/vllm-project/semantic-router/blob/6d5b26617284290a0f927bb68c5ae2fb94c50201/src/semantic-router/pkg/selection/cache_switch_economics.go#L87-L151) | 切替の採算に関する比較先。契約が定額で価格が取れなければ再読量・経過時間を別々に観測します。試算は複数台の同時予約には使えません。 |
| [RouteLLM](https://github.com/lm-sys/RouteLLM/tree/0b64fdafe049e596a3f5657c219329f24af24198) · [Apache-2.0](https://github.com/lm-sys/RouteLLM/blob/0b64fdafe049e596a3f5657c219329f24af24198/LICENSE) | [強弱2モデルとしきい値の選択](https://github.com/lm-sys/RouteLLM/blob/0b64fdafe049e596a3f5657c219329f24af24198/routellm/controller.py#L35-L55)。[最後のメッセージで振り分け](https://github.com/lm-sys/RouteLLM/blob/0b64fdafe049e596a3f5657c219329f24af24198/routellm/controller.py#L105-L115)ます。 | 単純な振り分けの比較基準に限定。参照実装は初回ターンのデータで訓練した点を明記しており、長期案件の引継ぎや復旧までの精度は別試験です。 |
| [llm-d Router](https://github.com/llm-d/llm-d-router/tree/d7eb94f5fe2dc1701d60b2acb6a334fc3e6802fe) · [Apache-2.0](https://github.com/llm-d/llm-d-router/blob/d7eb94f5fe2dc1701d60b2acb6a334fc3e6802fe/LICENSE) | [推論先の選定とモデル名の書換え](https://github.com/llm-d/llm-d-router/blob/d7eb94f5fe2dc1701d60b2acb6a334fc3e6802fe/README.md#L15-L31)、[待ち行列による負荷評価](https://github.com/llm-d/llm-d-router/blob/d7eb94f5fe2dc1701d60b2acb6a334fc3e6802fe/pkg/epp/framework/plugins/scheduling/scorer/loadaware/load_aware.go#L94-L118) | 自前の推論サーバーを複数運用する場合の候補。工程の適性と推論先の混雑を分けます。モデル名を書き換えた時は実モデルを確認します。現段階で追加の配備は不要です。 |

各ライセンス欄はリポジトリのルートで確認した表記です。モデルの重み・依存・配布物は未審査です。[Agent Routerの選定クレート](https://github.com/FlorianBruniaux/agent-router/blob/c16a15b3134970e4e4dffb71a1943bf457fd2c58/crates/router-policy/Cargo.toml)だけでも同じリポジトリの7クレートに直接依存するため、最初は既存のJSON入出力で比較します。製品依存や必須CIへの追加はありません。

## 2. 共有枠で二重に作らずに済む箇所

Agent Router の [セッション上限](https://github.com/FlorianBruniaux/agent-router/blob/c16a15b3134970e4e4dffb71a1943bf457fd2c58/crates/router-runtime/src/admission/budget.rs#L34-L58) は費用とトークンを同時に扱い、[予約と確定額の照合](https://github.com/FlorianBruniaux/agent-router/blob/c16a15b3134970e4e4dffb71a1943bf457fd2c58/crates/router-runtime/src/admission/budget_store.rs#L93-L154)を行います。[競合・再起動・未起動の返金・限度引下げの試験](https://github.com/FlorianBruniaux/agent-router/blob/c16a15b3134970e4e4dffb71a1943bf457fd2c58/crates/router-runtime/src/admission/budget_tests.rs#L49-L212) と [複数プロセスの競合試験](https://github.com/FlorianBruniaux/agent-router/blob/c16a15b3134970e4e4dffb71a1943bf457fd2c58/crates/router-runtime/src/admission/budget_tests.rs#L366-L390) は F-025 の受入例に使えます。

- 共通の操作IDで再送・親の上限・同時確保を突合し、予約の確定先を一つにします。両方の台帳が同額を予約する構成は避けます。
- 確保した配分と公式の消費反映は別の事象です。これらの試験からは、T3が示す週次の残量、短期枠、外部アプリ消費、査読と復旧の保護分まで一致するとは判定できません。[現行台帳](../../unharness/allowance.py)で照合を続けます。

## 3. 上流の出力例から既存の判定を通した結果

ソースを複製せず、固定版の公式JSONを一時的に読み、候補だけを[既存の試験用ホスト](../../unharness/test_placement.py)の設定に投影しました。選定器は[実際の place](../../unharness/placement.py)の試算を使い、判定前後で通常枠が25のままであることを確認しました。実モデルや上流のRust CLIは起動していません。

| 入力 | 検査した条件 | 結果 |
| --- | --- | --- |
| [v1の3工程](https://github.com/FlorianBruniaux/agent-router/blob/c16a15b3134970e4e4dffb71a1943bf457fd2c58/tests/fixtures/decisions/codex-implementation.json) | `decision.selected.plan.stages` の計画・実装・検証を各候補に投影。実装と検証のモデル名が同じで、推論の強さが異なる例。検証を独立査読と仮定 | 計画・実装は評価未取得で再試験対象2件。査読は独立性不明で保留1件 |
| [v2の計画](https://github.com/FlorianBruniaux/agent-router/blob/c16a15b3134970e4e4dffb71a1943bf457fd2c58/crates/agent-router-cli/tests/golden/route-phase-plan.json) と [別の観測値](https://github.com/FlorianBruniaux/agent-router/blob/c16a15b3134970e4e4dffb71a1943bf457fd2c58/crates/agent-router-cli/tests/golden/route-phase-plan-unknown.json) | `snapshot_hash` が異なり、`selected.candidate` が等しいことを照合。計画候補を個別に投影 | 両方とも評価未取得で再試験対象。候補が同じでも観測条件の同一性を仮定しません |
| 正常対照 | v1の実装モデル名と、ホストが用意した合成の同条件・独立採点済み3ケースを使用 | 試算1件成立。予約・起動0件 |

候補にはテスト用の許可と模擬能力を付け、実績を外す場合は `proof=None`、査読系列が未確認なら `independent=None` としました。上流による不正な判定が5件あったという意味ではありません。**選定案から評価・独立性・支払許可を推測しない**境界の試験です。

## 4. 次の検証で追加する条件

1. **同じモデルの設定差**。推論の強さ・利用スキル・ツール権限を評価条件と経路の制約に結び、モデル名だけが一致する旧評価の流用を試します。
2. **交代による損失**。引継ぎ、再読、キャッシュ再作成、再検査、査読のやり直しを含む受領までの時間と消費を、同じ担当を続けた場合と比較します。許可失効や必須不合格で続行できない場合は損失の大小で継続させません。
3. **同名モデルの成績低下**。同じ課題・工程・条件で独立判定が揃った前後を比較します。採点数の不足、課題の難度差、実施者の選択に伴う偏りを記録し、対象候補の隔離再評価へ回します。全作業は停止させません。
4. **局所的な停滞**。反復エラーの原因を入力不備・環境停止・権限・モデルの能力に分けます。担当を替えても解消しない原因に高額なモデルを投入せず、修復後は既存受領から再開します。
