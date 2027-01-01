# 同じ損失を生む原因を切り分ける

[診断の設計](../../docs/design/diagnosis.md) に沿って、送信側の回線と受信側の処理能力を変えた4通りの予測を、手計算した合成の観測値と照合します。実行には Python 標準ライブラリと同梱の [シミュレータ](../../modules/design_cycle/flow.py) を使います。リポジトリ直下で実行してください。

```sh
python3 -B experiments/diagnostic_models/flow_diagnosis.py
python3 -B -m unittest discover -s experiments/diagnostic_models -p 'test_*.py'
```

出力の `diagnoses.aggregate` では、合計だけを見ると回線・受信側・両方の3候補が残ります。`next` は候補を区別できる最初の観測項目です。送信側で損失を観測した `sender_loss` でも2候補が残り、回線だけを増強した別試験が必要になります。未観測の `null` と損失ゼロは区別します。

`changes` は条件を変えた予測です。`rollback` は設定を戻して空のキューからやり直します。`section_coverage` は観測された差をモデルが表現できるかを調べます。値や増減方向の一致は別に照合します。

## 予測の固定と照合（`prediction_check.py`）

`prediction_check.py` は事前予測（`prospective`）と過去再生（`retrospective`）を分けて扱い、予測仕様を SHA-256 ダイジェストで固定したうえで実測と照合します。推測値や暗黙の既定値は置かず、必須キーの欠落・余分キー・指標集合の不一致・時刻の逆転・照合不能な結果はすべて拒否または `hold` にします。出力の `authorize_handoff` / `authorize_merge` は常に `False` です。

### 必須キーと選択肢

- **`freeze_prediction(spec)`**（全10キー必須・余分キー不可。`digest` 付き入力は拒否）:
  - `prediction_id`, `target_version`: 前後空白のない非空文字列
  - `mode`: `"prospective"` または `"retrospective"`
  - `frozen_at`: 時差付き ISO8601 文字列
  - `environment`, `inputs`, `proposal`: 実質的に空でない辞書（全階層で前後空白のない非空文字列キーのみ）
  - `baseline`, `predictions`: 非空辞書で指標集合の完全一致が必須
  - `predictions[metric]`（全8キー必須・余分キー不可）: `predicted`, `interval` (`[low, high]`、`low <= predicted <= high` かつ有限幅), `direction` (`"lower_is_better"` / `"higher_is_better"`), `unit`（`_s` は `"s"`、`_count` は `"count"`）, `domain` (`"ci_parallel"` / `"review_wait"` / `"handoff"`、`DOMAIN_METRICS` と整合必須), `side_effect` (`bool`), `allow_zero` (`bool`), `non_negative` (`bool`、既知の時間・件数指標は `True` 必須)。絶対値分母 `abs(predicted)` と改善量分母 `abs(predicted - baseline)` はどちらも `1e-9` 以上が必須です。
  - `acceptance`（全6キー必須・余分キー不可）: `max_abs_rel_error`, `max_delta_rel_error`, `neutral_band`（非負有限数）、`min_abs_hit_rate`, `min_delta_hit_rate`, `min_interval_coverage`（`0.0`〜`1.0` の有限数）
- **`verify_frozen(frozen, *, expected_digest=None)`**: `{"spec": ..., "digest": ...}` の完全検証とダイジェスト照合。
- **`evaluate_prediction(frozen, observation, *, expected_digest=None, evaluated_at=None)`**:
  - `observation`（全9キー必須・余分キー不可）: `prediction_id`, `target_version`, `digest`, `environment`, `inputs`, `measurement_started_at`, `observed_at`, `actuals`, `stop_causes`。
  - 時刻は UTC に正規化して比較します（`Z` と `+00:00` の同一瞬間は一致）。`prospective` は `frozen_at <= measurement_started_at <= observed_at <= evaluated_at`、`retrospective` は `measurement_started_at <= observed_at <= evaluated_at` を要求します。
  - `stop_causes` は `ci_parallel` / `review_wait` / `handoff` のみ指定でき、`"unknown"` / `"不明"` / `"TBD"` / `"?"` / `"特定不能"` / `"観測不能"` 等（末尾句読点除去・小文字化）は未観測（`stop_cause: "unknown"`, `cause_observed: False`）として扱います。
  - 結びつけ・時刻に誤りがあれば `decision="hold"` かつ的中率・包含率は `None` です。外部ダイジェスト照合の有無は `external_digest_verified` に記録されます。
- **`summarize_evaluations(pairs, *, expected_mode=None, expected_digests=None)`**:
  - 判定済み結果ではなく `(frozen, observation)` の組（または `{"frozen": ..., "observation": ...}`）を受け取り、毎回その場で再照合します。重複 `prediction_id`・`digest` 不一致・`mode` 不一致・結びつけ/時刻誤りの組は集計の分母・分子から完全に除外し、`excluded_count` と `excluded` に理由付きで記録します。

> **限界**: 単独の SHA-256 ダイジェストだけでは、同じ `prediction_id` で内容や `mode` を変えて新しく固定し直す操作（ダイジェストの付け直し）を防げません。事前の改ざん耐性が必要な運用では、最初の `(prediction_id, digest)` を外部の変更不能な記録に残し、評価時に `expected_digest`、集計時に `expected_digests` を渡して照合してください。

### 実行例（固定・実測・照合・集計）

```python
from experiments.diagnostic_models.prediction_check import (
    evaluate_prediction,
    freeze_prediction,
    summarize_evaluations,
)

spec = {
    "prediction_id": "exp-001",
    "mode": "prospective",
    "target_version": "v1.0.0",
    "environment": {"os": "windows"},
    "inputs": {"workload": "ci-sample"},
    "baseline": {"wall_time_s": 100.0},
    "proposal": {"change": "enable parallel jobs"},
    "predictions": {
        "wall_time_s": {
            "predicted": 60.0,
            "interval": [50.0, 70.0],
            "direction": "lower_is_better",
            "unit": "s",
            "domain": "ci_parallel",
            "side_effect": False,
            "allow_zero": False,
            "non_negative": True,
        }
    },
    "acceptance": {
        "max_abs_rel_error": 0.2,
        "max_delta_rel_error": 0.2,
        "min_abs_hit_rate": 1.0,
        "min_delta_hit_rate": 1.0,
        "min_interval_coverage": 1.0,
        "neutral_band": 0.0,
    },
    "frozen_at": "2027-01-01T00:00:00Z",
}

frozen = freeze_prediction(spec)
observation = {
    "prediction_id": "exp-001",
    "target_version": "v1.0.0",
    "digest": frozen["digest"],
    "environment": {"os": "windows"},
    "inputs": {"workload": "ci-sample"},
    "measurement_started_at": "2027-01-01T00:05:00Z",
    "observed_at": "2027-01-01T00:10:00+00:00",
    "actuals": {"wall_time_s": 58.0},
    "stop_causes": {"ci_parallel": "unknown"},
}

result = evaluate_prediction(
    frozen,
    observation,
    expected_digest=frozen["digest"],
    evaluated_at="2027-01-01T00:15:00Z",
)
summary = summarize_evaluations(
    [(frozen, observation)],
    expected_mode="prospective",
    expected_digests={"exp-001": frozen["digest"]},
)

assert result["decision"] == "adopt_candidate"
assert result["external_digest_verified"] is True
assert result["authorize_handoff"] is False
assert result["authorize_merge"] is False
assert summary["by_mode"]["prospective"]["count"] == 1
assert summary["excluded_count"] == 0
```
