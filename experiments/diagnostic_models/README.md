# 同じ損失を生む原因を切り分ける

[診断の設計](../../docs/design/diagnosis.md) に沿って、送信側の回線と受信側の処理能力を変えた4通りの予測を、手計算した合成の観測値と照合します。実行には Python 標準ライブラリと同梱の [シミュレータ](../../modules/design_cycle/flow.py) を使います。リポジトリ直下で実行してください。

```sh
python3 -B experiments/diagnostic_models/flow_diagnosis.py
python3 -B -m unittest discover -s experiments/diagnostic_models -p 'test_*.py'
```

出力の `diagnoses.aggregate` では、合計だけを見ると回線・受信側・両方の3候補が残ります。`next` は候補を区別できる最初の観測項目です。送信側で損失を観測した `sender_loss` でも2候補が残り、回線だけを増強した別試験が必要になります。未観測の `null` と損失ゼロは区別します。

`changes` は条件を変えた予測です。`rollback` は設定を戻して空のキューからやり直します。`section_coverage` は観測された差をモデルが表現できるかを調べます。値や増減方向の一致は別に照合します。

prediction_check.py`）

`prediction_check.py` は事前予測（`prospective`）と過去再生（`retrospective`）を分けて扱い、予測仕様を SHA-256 ダイジェストで固定したうえで実測と照合します。出力の `authorize_handoff` / `authorize_merge` は常に `False` です。

- `freeze_prediction(spec)`: 時差付き ISO8601 の `frozen_at`、空でない `environment` / `inputs` / `proposal`、文字列キーのみの辞書、負不可・0 許可、単位・領域整合（`DOMAIN_METRICS`）、有限区間幅、分母の妥当範囲、既知の `acceptance` 条件（`max_abs_rel_error` / `max_delta_rel_error` / `min_abs_hit_rate` / `min_delta_hit_rate` / `min_interval_coverage` / `require_interval_coverage` / `neutral_band`）を検証して固定します。
- `verify_frozen(frozen, expected_digest=...)`: ダイジェスト照合に加えて仕様全体を再検証します。外部の変更不能な記録から取得した期待ダイジェストを渡すと一致を必須にします。
- `evaluate_prediction(frozen, observation, expected_digest=..., evaluated_at=...)`: `prediction_id` / `target_version` / `digest` / `environment` / `inputs` の一致と、`frozen_at` / `observed_at` / `evaluated_at` の時差付き ISO8601 形式・順序（`prospective` では `frozen_at <= observed_at <= evaluated_at`）を確認し、未予測指標の悪化・改善量固有の分母（`delta_denominator`、未指定時は `abs(predicted - baseline)`）・単位別の区間幅（`interval_widths_by_metric` / `interval_widths_by_unit`）・全受入条件を評価します。いずれかが欠落・不一致・未達なら `hold` にします。
- `summarize_evaluations(evaluations, frozen_records=..., expected_mode=...)`: 固定記録から `mode` と `digest` を確認し、同一 `prediction_id` の重複を拒否したうえで、評価対象指標数（`evaluated_metric_count`）と欠測数（`missing_metric_count`）を併記して集計します。

> **限界**: 単独の SHA-256 ダイジェストだけでは、同じ `prediction_id` で内容や `mode` を変えて新しく固定し直す操作（ダイジェストの付け直し）を防げません。事前の改ざん耐性が必要な運用では、最初の `(prediction_id, digest, frozen_at)` を外部の変更不能な記録（append-only ログや別管理の台帳）に残し、評価時に `expected_digest` を、集計時に `frozen_records` を渡して照合してください。
