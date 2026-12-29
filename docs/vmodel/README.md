# 要求から運用試験まで

文書は設計案です。上流の要求と、下流で独立に観測する結果を照合します。番号はテンプレートの区分に対応し、この配布物が扱う範囲に絞っています。

| 設計の出発点 | 確認に使う文書 |
| --- | --- |
| [企画](L0-charter.md)と[業務要求](L1-requirements.md) | [運用試験](L14-operational-test-design.md) |
| [画面一覧](L2-screen-list.md)と[画面設計](L4-ui-standard.md) | [利用体験の検証](L10-ux-validation.md) |
| [機能要件と方式の提案](L3-functional-requirements.md) | [要件との対応](L11-trace-uat.md)と[受入試験](L12-acceptance-test-design.md) |
| [構成](L4-architecture.md)、[機能](L4-function.md)、[データ](L4-data.md)、[外部接続](L4-external-if.md)、[セキュリティ](L4-security.md) | [システム試験](L9-system-test-design.md) |

例として、同じ依頼を別の端末から照会する場合を考えます。[F-007](../design/features/F-007.json)の要件を読み、AT-07 の操作で実行 ID や起動数を確かめます。端末の表示が一致しても、受付と実行機で別の版を参照していれば追跡に失敗しています。

編集前に[設計の更新方法](../design/README.md)と[調査記録](research.md)を確認できます。文書テンプレートの由来とライセンスは[第三者表記](../../THIRD_PARTY_NOTICES.md)を参照してください。

## 設計の補足

以下の文書は設計案です。対象に含める環境と検証条件を決める際に参照してください。

- [サーバー・インフラ設計](optional/026-server-infrastructure-design.md)
- [信頼性・復旧・業務継続設計](optional/035-reliability-dr-bcp-design.md)
- [AI成果物の検証設計](optional/049-ai-output-verification-design.md)
- [停止・再開・実行記録の設計](optional/050-stop-resume-execution-log-design.md)
