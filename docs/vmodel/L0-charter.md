---
doc_type_id: DOC-L0-CHARTER
layer: L0
status: draft
source_id: [ZIP-DOC-001]
source_entries:
  - zip_entry: "vmodel-docgen-clean/templates/01_企画書.yaml"
    sha256: "sha256:e83807e2a7e65f0b4b65d0180a4f0e9194899b7571a4494ecedb11be75b0ee50"
disposition_target: docs/vmodel/L0-charter.md
template_revision: fd85e5acb9083ab37733c3e1c0be5578997b91bf
pair_artifact: docs/vmodel/L14-operational-test-design.md
---

<!-- Modified by UNHARNESS. Requirements, tests, pairings and references were changed. See ../../THIRD_PARTY_NOTICES.md. -->

# UNHARNESS の目的

同じ開発依頼を複数の端末や担当の間で引き継ぐとき、誰がどの版を検査し、何を実行し、どこまで完了したかを後から追えるようにします。依頼の送信、作業の実行、結果の受領は別々に記録します。

例えば、検査中に端末が切断されたとします。別の端末から元の依頼を照会して、追加の起動や利用量の二重計上が起きないことを確かめます。再接続時に対象版が変わっていたら、古い結果を新しい版の合否には使いません。

## 課題と検証方法

各行の R は[業務要求](L1-requirements.md)を指します。運用時の確認方法は[運用試験](L14-operational-test-design.md)で扱います。

| ID | 起き得ること | 影響 | 検証方法と対応する要求 |
| --- | --- | --- | --- |
| P1 | 旧環境の設定が生成物に戻る | 更新や復旧が旧配布元に依存 | 空環境で自己開発と切戻しを反復。既存案件で導入から修正版の受領・解除までを再現。R-001、R-005、R-006、R-013 |
| P2 | 利用側だけ先に変更が出る | 仕様不整合とレビューのやり直し | 2リポジトリの合流順、対象版と判定者を照合。R-002、R-003、R-009 |
| P3 | 端末の移動中に結果が不明になる | 二重実行や別作業への誤返信 | 依頼を一意に再照会し、回答先を版まで固定。R-004、R-010 |
| P4 | 利用権と実費の負担が混ざる | 他者の結果参照や意図しない課金 | 契約・案件別に権限と同意を確認。R-007 |
| P5 | 一つの作業が資源を占有する | ほかの作業もレビューも進まない | 空き端末を選び、モデル共有枠を別に予約。R-008、R-011 |
| P6 | 配備先の変更が全面改修になる | 運用や復旧が特定PCに依存 | 管理と実行の移行を分け、同じ成果物で比較。R-012 |

## 試作の範囲

まずローカルの合成データで、依頼の重複、失効、担当交代、別案件との混同や復旧失敗を再現します。実環境での認証、配備、課金や製品の受入には、個別の権限と独立した確認が必要です。設計上の選択肢と実装の有無は[要件](../../REQUIREMENTS.md)と[受入条件](../../ACCEPTANCE.md)で区別します。
