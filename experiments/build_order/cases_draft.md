# 事例から作る表（合成例）

> **事例はすべて合成です。** 実在の部品の撤去可否を示しません。「成立」は、行の記述どうしの関係で成り立つという意味です。

| 事例 | 固定した内容（git blob の SHA-1、改行は LF） |
| --- | --- |
| ガバナンス | `2711fb4f347d5e5fb630b14f647c6ec16d886734` の `cases/governance.json` |
| システム化 | `8ca6cf4c999e77c178449aceeae9c49d993b0850` の `cases/systemize.json` |
| CI強化 | `bc689b1a405e7cb7ffda56782bbabce55b351ea2` の `cases/ci.json` |

再現: `python table.py --for21 cases/governance.json cases/systemize.json cases/ci.json`。事例を変えたら、上の値と下の出力を作り直します。

## 事例ごとの表（出力）

### ガバナンス

| 残す保証 | 最小の部品と証拠 | 次に可能な作業 | 外せる旧依存（今の判定） | 先に切り離す利用先・代替が必要な箇所 | 失効時に戻す処理 |
| --- | --- | --- | --- | --- | --- |
| 作成した系列の査読を独立として数えない | review-separation（measured・keep。条件: author-record または author-attested。`synthetic:governance/review-separation`） | selection-by-floor | rank-admission（不成立） | review-separation の利用先: head-binding、rank-admission、selection-by-floor | 直前の構成へ戻す |
| どの系列が版を書いたか | author-record（measured・replace_then_remove。条件: なし。`synthetic:governance/author-record`）<br>author-attested（assumed・keep。条件: ext:監督側の登録。`synthetic:governance/author-attested`） | — | — | author-record の利用先: review-separation<br>author-record の代わり: author-attested<br>author-attested の利用先: review-separation | 直前の構成へ戻す |
| 別の版の判定を使わない | head-binding（measured・keep。条件: review-separation。`synthetic:governance/head-binding`） | — | — | head-binding の利用先: unknown:導入先の合流操作 | 直前の構成へ戻す |
| 下限未満のモデルに査読させない | model-floor（record・keep。条件: なし。`synthetic:governance/model-floor`） | — | — | model-floor の利用先: rank-admission、selection-by-floor | 直前の構成へ戻す |
| 順位の低い査読を受理しない | rank-admission（measured・removable。条件: review-separation＋model-floor。`synthetic:governance/rank-admission`） | — | — | — | 直前の構成へ戻す |
| 査読の担当を選べる | selection-by-floor（assumed・keep。条件: review-separation＋model-floor。`synthetic:governance/selection-by-floor`） | — | — | — | 直前の構成へ戻す |
| 合格の撤回が残る | withdrawal-record（unknown・unknown。条件: なし。`synthetic:governance/withdrawal-record`） | — | — | — | 直前の構成へ戻す |

**単独撤去の判定**（区分が keep の行は区分どおり不成立なので省きます）

確定の行（measured・record）だけで決まる:

- author-record（replace_then_remove）: 不成立。保証の喪失: どの系列が版を書いたか（synthetic-gov／合流の門）（未観測の外部条件が全て成立すれば成立）
- rank-admission（removable）: 不成立。保証の喪失: 順位の低い査読を受理しない（synthetic-gov／合流の門）

assumed・unknown・保留が入る:

- withdrawal-record（unknown）: 保留。対象の成立が未確認: withdrawal-record

**続けて外せる順**（keep・unknown 以外を、成立する順に1つずつ）

- 全行: 無し
- assumed の行を除く: 無し

**同時に外すと保証が消える組**

- 無し

**入力の食い違い・不足の候補**（直していない。上の利用先の欄は事例の used_by のまま）

- rank-admission: 区分は removable だが、同じ保証を持つ置換先の行が無い

### システム化

| 残す保証 | 最小の部品と証拠 | 次に可能な作業 | 外せる旧依存（今の判定） | 先に切り離す利用先・代替が必要な箇所 | 失効時に戻す処理 |
| --- | --- | --- | --- | --- | --- |
| 前段の持ち主確認を手順が求める | po-r3-confirmation（record・keep。条件: なし。`synthetic:systemize/po-r3-confirmation`） | reverse-intent-source | — | po-r3-confirmation の利用先: reverse-intent-source | 直前の構成へ戻す |
| 裏付けの無い観測を要求にしないことを手順が求める | reverse-intent-source（record・keep。条件: po-r3-confirmation。`synthetic:systemize/reverse-intent-source`） | reverse-layer-decision-record | — | reverse-intent-source の利用先: reverse-layer-decision-record | 直前の構成へ戻す |
| 影響する層の判定と理由を書くことを求める | plan-layer-impact-record（record・replace_then_remove。条件: なし。`synthetic:systemize/plan-layer-impact-record`）<br>reverse-layer-decision-record（record・keep。条件: reverse-intent-source。`synthetic:systemize/reverse-layer-decision-record`） | derived-unresolved-list | plan-layer-impact-record（不成立） | plan-layer-impact-record の利用先: plan-layer-impact-gate、plan-route-gate、reverse-r4-exit<br>plan-layer-impact-record の代わり: reverse-layer-decision-record<br>reverse-layer-decision-record の利用先: reverse-r4-exit、derived-unresolved-list | 直前の構成へ戻す |
| 全面見直しでは、影響が無くても3層を判定する | plan-fullback-three-layers（record・unknown。条件: なし。`synthetic:systemize/plan-fullback-three-layers`） | — | — | plan-fullback-three-layers の利用先: plan-layer-impact-gate | 直前の構成へ戻す |
| 3層の判定と理由が欠けたら機械が止める | plan-layer-impact-gate（record・unknown。条件: plan-layer-impact-record＋plan-fullback-three-layers。`synthetic:systemize/plan-layer-impact-gate`） | — | — | — | 直前の構成へ戻す |
| 上流へ戻す理由が無ければ機械が止める | plan-route-gate（record・unknown。条件: plan-layer-impact-record。`synthetic:systemize/plan-route-gate`） | — | — | — | 直前の構成へ戻す |
| 工程を閉じる手順が層の判定を求める | reverse-r4-exit（record・keep。条件: plan-layer-impact-record または reverse-layer-decision-record。`synthetic:systemize/reverse-r4-exit`） | — | — | — | 直前の構成へ戻す |
| 不明の機能を復元済みに数えない | derived-unresolved-list（record・merge。条件: reverse-layer-decision-record。`synthetic:systemize/derived-unresolved-list`） | — | — | — | 直前の構成へ戻す |
| 作業の単位と範囲を書く場所が定まっている | plan-contract-copy（record・replace_then_remove。条件: なし。`synthetic:systemize/plan-contract-copy`）<br>issue-and-design-doc（record・keep。条件: なし。`synthetic:systemize/issue-and-design-doc`） | — | plan-contract-copy（成立）、手書きの状態欄（説明のみ・未判定） | plan-contract-copy の代わり: issue-and-design-doc | 直前の構成へ戻す |
| 漏れた機能が数えられる | feature-denominator（unknown・unknown。条件: なし。`synthetic:systemize/feature-denominator`） | — | — | — | 直前の構成へ戻す |

**単独撤去の判定**（区分が keep の行は区分どおり不成立なので省きます）

確定の行（measured・record）だけで決まる:

- plan-layer-impact-record（replace_then_remove）: 不成立。保証の喪失: 3層の判定と理由が欠けたら機械が止める（合成の工程／工程R4の出口）
- plan-fullback-three-layers（unknown）: 不成立。保証の喪失: 3層の判定と理由が欠けたら機械が止める（合成の工程／工程R4の出口）
- plan-layer-impact-gate（unknown）: 不成立。保証の喪失: 3層の判定と理由が欠けたら機械が止める（合成の工程／工程R4の出口）
- plan-route-gate（unknown）: 不成立。保証の喪失: 上流へ戻す理由が無ければ機械が止める（合成の工程／工程R4の出口）
- derived-unresolved-list（merge）: 不成立。保証の喪失: 不明の機能を復元済みに数えない（合成の工程／工程R4の出口）
- plan-contract-copy（replace_then_remove）: 成立。欠ける条件なし

assumed・unknown・保留が入る:

- feature-denominator（unknown）: 保留。対象の成立が未確認: feature-denominator

**続けて外せる順**（keep・unknown 以外を、成立する順に1つずつ）

- 全行: plan-contract-copy
- assumed の行を除く: plan-contract-copy

**同時に外すと保証が消える組**

- issue-and-design-doc ＋ plan-contract-copy

**入力の食い違い・不足の候補**（直していない。上の利用先の欄は事例の used_by のまま）

- 無し

### CI強化

| 残す保証 | 最小の部品と証拠 | 次に可能な作業 | 外せる旧依存（今の判定） | 先に切り離す利用先・代替が必要な箇所 | 失効時に戻す処理 |
| --- | --- | --- | --- | --- | --- |
| どの変更でも検査が起動する | ci-universal-trigger（record・keep。条件: なし。`synthetic:ci/ci-universal-trigger`） | ci-aggregate | — | ci-universal-trigger の利用先: ci-aggregate、ci-job-split、ci-serial-linux-job | 直前の構成へ戻す |
| 2つのOSで回帰を実行する | ci-two-leg（record・keep。条件: なし。`synthetic:ci/ci-two-leg`） | ci-aggregate | — | ci-two-leg の利用先: ci-aggregate | 直前の構成へ戻す |
| 必要な全jobの成功だけを一つの結果にする | ci-aggregate（record・keep。条件: ci-universal-trigger＋ci-two-leg。`synthetic:ci/ci-aggregate`） | ci-job-split | — | ci-aggregate の利用先: ci-linux-coverage、ci-check-manifest、ci-serial-linux-job | 直前の構成へ戻す |
| Linux側の必要な検査が全部走り、結果が必須の集約に届く | ci-serial-linux-job（record・replace_then_remove。条件: ci-universal-trigger＋ci-aggregate。`synthetic:ci/ci-serial-linux-job`）<br>ci-linux-coverage（record・keep。条件: ci-serial-linux-job＋ci-aggregate または ci-job-split＋ci-aggregate＋ci-check-manifest＋ci-per-job-setup＋ci-linux-colocated。`synthetic:ci/ci-linux-coverage`） | — | — | ci-serial-linux-job の利用先: ci-linux-coverage<br>ci-serial-linux-job の代わり: ci-linux-coverage | 直前の構成へ戻す |
| 分割の前後で検査の集合が同じ | ci-check-manifest（record・keep。条件: ci-aggregate。`synthetic:ci/ci-check-manifest`） | ci-linux-coverage | — | ci-check-manifest の利用先: ci-linux-coverage | 直前の構成へ戻す |
| 責務ごとの失敗を並行して返す | ci-job-split（record・keep。条件: ci-universal-trigger。`synthetic:ci/ci-job-split`） | ci-linux-coverage | ci-serial-linux-job（成立） | ci-job-split の利用先: ci-linux-coverage、ci-linux-colocated、ci-per-job-setup | 直前の構成へ戻す |
| 各jobが他jobの状態に依存せず実行できる | ci-per-job-setup（record・keep。条件: ci-job-split。`synthetic:ci/ci-per-job-setup`） | — | — | ci-per-job-setup の利用先: ci-linux-coverage | 直前の構成へ戻す |
| 回帰の試験が前段の出力を読める | ci-linux-colocated（record・keep。条件: ci-job-split。`synthetic:ci/ci-linux-colocated`） | — | — | ci-linux-colocated の利用先: ci-linux-coverage | 直前の構成へ戻す |
| 対象外の変更では設計の検査を起動しない | ci-path-filter（measured・simplify。条件: なし。`synthetic:ci/ci-path-filter`） | — | — | — | 直前の構成へ戻す |

**単独撤去の判定**（区分が keep の行は区分どおり不成立なので省きます）

確定の行（measured・record）だけで決まる:

- ci-serial-linux-job（replace_then_remove）: 成立。欠ける条件なし
- ci-path-filter（simplify）: 不成立。保証の喪失: 対象外の変更では設計の検査を起動しない（synthetic-ci／合成リポジトリのCI）

assumed・unknown・保留が入る:

- 無し

**続けて外せる順**（keep・unknown 以外を、成立する順に1つずつ）

- 全行: ci-serial-linux-job
- assumed の行を除く: ci-serial-linux-job

**同時に外すと保証が消える組**

- ci-linux-coverage ＋ ci-serial-linux-job

**入力の食い違い・不足の候補**（直していない。上の利用先の欄は事例の used_by のまま）

- 無し
