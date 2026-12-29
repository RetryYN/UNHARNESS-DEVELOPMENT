# UNHARNESS

人が目的と委任範囲を決め、AI が変更、検査、独立査読の手配から結果の引渡しまで進めるための開発基盤です。まず UNHARNESS 自身の開発で試します。

[要件定義](REQUIREMENTS.md)で判断の責任と完了条件を整理し、[開発計画](ROADMAP.md#開発の4段階)に沿って **ガバナンス整理 → 仕組み化 → 自走基盤の整備 → 本格開始** と進めます。[小変更の例](docs/governance/self-application.md#小変更を受領まで追う例)では一件の依頼を各段階でどう扱うかを示します。

たとえば、検査を送った直後に画面が閉じた場合、再送と再照会では必要な処理が違います。依頼 ID、対象版、実行記録を突き合わせ、起動数と受領数を別々に確認します。[F-007 の設計](docs/design/features/F-007.json)と[受入条件](ACCEPTANCE.md#b-横断開発とmcp)がこの例を扱います。

**[All Rights Reserved](LICENSE.md)**　独自部分の利用には、法令等で認められる場合を除き、権利者の事前の書面による許諾が必要です。

## 最初の実行

開発に使う場合は、最初のコミット前に[メール欄の設定と送信前の検査](TESTING.md#送信前の自動検査)を済ませてください。クローンしただけではローカルの送信前検査は有効になりません。

Python 3.12 以降でリポジトリのルートから実行します。Windows では `python3` を `python` に読み替えます。以下はローカルのサンプルを読み、計画と設計の整合性を表示します。認証情報は使いません。

```sh
python3 -B tools/process_plan.py docs/design/examples/local.json --json
python3 -B tools/requirement_order.py --focus F-007 --order build
python3 -B tools/check_vmodel_docs.py
```

最初の結果が `plan-only` なら、[表示文言を変える小さな依頼](docs/design/examples/local.json)に使う工程と試験の候補が出ています。次のコマンドでは F-007 に必要な定義と依存先を確認できます。計画の生成だけで作業が実行されたり、変更が承認されたりすることはありません。

## どこから読むか

| 目的 | 入口 |
| --- | --- |
| 開発を続ける | [GitHub 運用ルール](CONTRIBUTING.md) · [課題と提案の索引](DEVELOPMENT.md) · [検証の記録](docs/governance/decision-notes.md) · [機能ごとの優先度](ROADMAP.md) · [開発方針](HARNESS-POLICY.md) |
| 要件を追う | [企画と業務要求](docs/vmodel/README.md) · [要件](REQUIREMENTS.md) · [受入試験](ACCEPTANCE.md) |
| 設計を変える | [変更手順](docs/design/README.md) · [機能と試験の対応表](docs/design/index.md) |
| 実装を読む | [受付と実行](unharness/runtime.py) · [担当と資源](unharness/placement.py) · [独立したレビュー](unharness/review.ts) |
| 不具合を再現する | [実験の範囲](experiments/README.md) · [試験の実行方法](TESTING.md) |
| ローカルで試す | [環境の準備](LOCAL.md) · [独立試験](experiments/independent/README.md) · [実行部品](unharness/README.md) |
| 画面を確認する | [UNCODE](uncode/README.md) · [ブラウザ操作](experiments/uncode-browser/README.md) · [画面と動画の試験](experiments/design_system/README.md) |
| 部品の採用を検討する | [比較の方針](OSS.md) · [候補一覧](OSS-CANDIDATES.md) · [採用前の確認](PREFLIGHT.md) |
| 導入と復旧を検討する | [再構成計画](REBUILD.md) · [実行環境](INFRA.md) · [製品ごとの分離](INFRA-PRODUCTS.md) |

## 現在の範囲

ローカル開発用の試作です。試験には架空のプロジェクト、履歴、権限、利用量を使います。実サービスの運用データ、配備設定、利用者の端末設定は含みません。UNCODE には選択中の作業を読み取る画面、更新の購読と返信の部品があります。標準の試験では合成データと模擬ホストを使います。実際のホストへの接続、返信、運用への適用は別に検証してください。

公開前には[配布物とコミットの確認手順](TESTING.md#公開前の確認)を参照してください。問い合わせや変更の説明に個人の連絡先、認証情報、実案件の識別子、ログ原文を入れないでください。

## ライセンス

公開や実行手順の掲載による利用許諾はありません。利用、改変、再配布、サービスへの組み込み、AI の学習・評価などの条件は[権利留保の通知](LICENSE.md)をご覧ください。文書テンプレートなどの条件と変更箇所は[第三者表記](THIRD_PARTY_NOTICES.md)に記載しています。
