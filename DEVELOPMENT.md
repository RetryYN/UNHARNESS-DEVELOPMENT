# 次の開発課題

[開発計画](ROADMAP.md)は機能単位の優先度を示します。ここでは複数の機能に関わる作業を、手元で検証できる単位に分けています。各項目は検討中で、採用や合流の記録を兼ねません。

## 最初の作業と進め方

最初は Issue #14 の[小変更](docs/governance/self-application.md#小変更を受領まで追う例)を使います。表記を直す委任で判定そのものを変更できないこと、査読担当が実装に参加した場合に別の判定役を選べることを確かめます。同じ例を段階2で試験にし、段階3で実際に受け手まで追います。

| [開発段階](ROADMAP.md#開発の4段階) | 関連する Issue | 次の作業に渡すもの |
| --- | --- | --- |
| [1 ガバナンス整理](https://github.com/RetryYN/UNHARNESS-DEVELOPMENT/issues?q=is%3Aissue+is%3Aopen+label%3Aphase-1) | #14・16・17、#2・4 | 原指示と対象版、委任・交代・停止の範囲、独立判定の候補、部品と依存の由来 |
| [2 仕組み化](https://github.com/RetryYN/UNHARNESS-DEVELOPMENT/issues?q=is%3Aissue+is%3Aopen+label%3Aphase-2) | #2〜8・14・15・17・18 | 固定した入力と接続先、比較試験、必須検査の起動・完走記録、再送と差戻しの再現手順 |
| [3 自走基盤の整備](https://github.com/RetryYN/UNHARNESS-DEVELOPMENT/issues?q=is%3Aissue+is%3Aopen+label%3Aphase-3) | #1・8・9・14・16・17・19 | 予約競合・切断からの復旧、割当から受領までの連続試行、基準版候補の独立判定 |
| [4 本格開始](https://github.com/RetryYN/UNHARNESS-DEVELOPMENT/issues?q=is%3Aissue+is%3Aopen+label%3Aphase-4) | #10〜13 | 複数の作業先での検証、実際の障害と改善効果、引継ぎの記録。UNCODE は対象に含める場合に確認 |

段階名から GitHub の未完了課題を絞り込めます。`phase-1`〜`phase-4` は関連する段階を示し、複数付けられます。進捗や完了の判定は各課題で、現在の担当と未割当の作業は [Issue #1 の進捗欄](https://github.com/RetryYN/UNHARNESS-DEVELOPMENT/issues/1)で確認します。例えば #14 の権限を整理した時点では、連続した自己適用は未確認です。見送った PR と再検討の論点は下の表に残します。

## 開発課題の索引

番号はこのリポジトリの GitHub Issue に対応します。現時点の状態と完了条件は各 Issue で、以前の試行で分かったことは下の課題名から確認できます。試行時の観測と現在の版での合否を分けて扱います。

| Issue | 検証の記録 | 次に確かめること |
| --- | --- | --- |
| 1 | [全体の独立開発](docs/governance/decision-notes.md#issue-1) | 同じ構成で依頼から結果の受領まで通し、手動介入と欠測を切り分ける |
| 2 | [入力の固定](docs/governance/decision-notes.md#issue-2) | 同じ版を空の出力先へ展開し、OS ごとの属性と内容を照合する |
| 3 | [更新証拠の照合](docs/governance/decision-notes.md#issue-3) | 異なる開始版から更新し、記録の保持と切戻しを確認する |
| 4 | [出所と依存](docs/governance/decision-notes.md#issue-4) | 直接・間接依存と配布物の帰属表示を照合する |
| 5 | [識別情報の変換](docs/governance/decision-notes.md#issue-5) | 再生成や部分登録からの復旧で二重起動しないか調べる |
| 6 | [接続先と検査範囲](docs/governance/decision-notes.md#issue-6) | 配布・更新・CI から実際に参照する先と試験範囲を列挙する |
| 7 | [比較試験](docs/governance/decision-notes.md#issue-7) | 単体と組合せの両方で同じ反例を検出できるか比べる |
| 8 | [組合せ試験](docs/governance/decision-notes.md#issue-8) | 更新中に停止し、編集、予約、受領済みの結果を照合して再開する |
| 9 | [基準版の固定](docs/governance/decision-notes.md#issue-9) | 依存を固定し、独立受入と復旧の証拠を構成ごとにそろえる |
| 10 | [複数リポジトリとMCP](docs/governance/decision-notes.md#issue-10) | 片側だけの完了、共有仕様の変更、MCP 単体での再開を試す |
| 11 | [引継ぎ](docs/governance/decision-notes.md#issue-11) | 空の環境で開発を再開し、以前の作業先への依存を調べる |
| 12 | [診断の検証](docs/governance/decision-notes.md#issue-12) | 同じ症状を異なる原因で再現し、予測と実測のずれを調べる |
| 13 | [UNCODEの連携](docs/governance/decision-notes.md#issue-13) | 一覧から詳細と返信先をたどり、失効時に古い回答を送らないか調べる |
| 14 | [開発手順の自己適用](docs/governance/decision-notes.md#issue-14) | 同じ構成で異なる変更3件の受付、担当、変更、査読、受領を版に結び、旧判定の失効と追加介入の有無を確認する |
| 15 | [既存部品の比較](docs/governance/decision-notes.md#issue-15) | 自作案と候補に同じ欠陥を入れ、見落としと交換手順を比較する |
| 16 | [委譲と担当交代](docs/governance/decision-notes.md#issue-16) | 前任者の停止中に、後任が必要な作業だけを引き継げるか調べる |
| 17 | [新着依頼の追跡](docs/governance/decision-notes.md#issue-17) | 通知の欠落、再送、順序逆転から未処理の依頼と待ち理由を復元する |
| 18 | [設計CIの起動と完走](docs/governance/decision-notes.md#issue-18) | 実験コードだけを変え、取り込み側の試験も完了したか確認する |
| 19 | [予約時の競合](docs/governance/decision-notes.md#issue-19) | 長い書込みと短い書込みの偏りを分け、未確定の予約と撤回の遅れを測る |

## 見送った提案

| PR | 関連する Issue | 再検討する場合の論点 |
| --- | --- | --- |
| 20 | 6・14・18 | CI が開始しない場合の試験と独立査読の分担。提案を根拠に検査や承認を省略しない |
| 21 | 7・8・19 | 台帳の順番待ちを隔離して再現する。処理量の条件を満たさなかったため既定への採用は見送り |
| 22 | 6・18 | 試験のワーカーを増やしたときに、検出範囲を保って所要時間を短縮できるかを比較する |

## 開発基盤を自分たちの変更に使う

| 課題 | 最初の確認 | 完了を判断する材料 |
| --- | --- | --- |
| 予約の競合と撤回 | 同じ台帳に複数の書き手を接続し、待ちの途中で一方を撤回する | 競合終了後に予約が重複せず、撤回の反映時刻、残留予約、失敗した書込みを再現できる |
| 試験の並列度 | 同じ対象版と資源上限で作業数を変えて比較する | 全試験の件数、故障の検出、待ち時間、CPU とメモリの消費を比較できる |
| CI の対象範囲 | 実験モジュールだけを変えて、その利用側の試験が対象になるか確認する | 設計検査と回帰試験の対象、実行結果、スキップ理由を別々に照合できる |
| 依頼の取りこぼし | 新着、再送、順序逆転、通知欠落を[受信箱](unharness/inbox.py)に与える | 再照会で依頼が復元され、待ち理由、必要な回答、次の担当が追える |
| 依頼と査読の独立性 | [開発手順](tools/development.py)で受付、着手、差戻し、再検査、受領を通す | 実装と同系列の自己承認がなく、対象版が変わると古い合格が失効する |
| 担当交代 | 適性、利用上限、失効した委任を個別に変える | 後任が必要な参照と残量だけを受け取り、重複実行せず再開する |

CI が起動しない場合には、起動条件、権限、利用制限を個別に記録します。未実行を合格と数えません。合流の可否や規則の変更には、対象プロジェクトでの独立した判断が必要です。

## 試作を比較する

- **診断と改善**　既知の障害を合成入力で再現し、[観測方法](experiments/research_quality/)を変えて見落としと誤検出を比較します。原因を特定できなかった条件と追加観測の費用も残します。
- **既存部品の利用**　候補ごとに出所、利用条件、依存、交換方法を確認し、同じ反例を自作案と候補の両方に与えます。採用前に復旧できることを確認します。
- **連携画面**　[UNCODE](uncode/README.md)と[ブラウザ試験](experiments/uncode-browser/README.md)で、一覧と詳細の一致、失効時の送信防止、再接続後の再照会を試します。実ホストでの接続や操作は別途検証します。

## 独立した開発環境を再現する

1. 読み取り専用の入力と空の作業先を用意し、入力の版、由来、権利表記を記録します。対象に関係のない履歴や接続先を持ち込みません。
2. 設定、CLI、生成物、配布先を[棚卸し](tools/inventory.py)と[接続先の検査](tools/destinations.py)で確認します。どちらも Git 管理領域（`.git`）やリンクを含む作業ツリーを直接渡すとエラーになるため、先に[展開処理](tools/snapshot.py)でまだ存在しない別の出力先 `<snap>` へ書き出し、`--root` で指定します。既存の空ディレクトリや過去の展開先を `--out` に指定すると上書き防止のため終了コード 1 で止まります。`--sha` には 40 桁のコミット SHA を渡します。収録している移行先・移行元の設定例と固定値は合成用です。

   Git Bash / Linux:

   ```sh
   python3 -B tools/snapshot.py --repo . --sha "$(git rev-parse HEAD)" --out <snap>
   python3 -B tools/inventory.py --root <snap>
   python3 -B tools/destinations.py --root <snap>
   ```

   Windows PowerShell 5.1（`--sha` の式は引用符で囲みません）:

   ```powershell
   python -B tools/snapshot.py --repo . --sha (git rev-parse HEAD).Trim() --out <snap>
   python -B tools/inventory.py --root <snap>
   python -B tools/destinations.py --root <snap>
   ```

   `inventory.py` の `review` と `destinations.py` の `blocked` は、正常に検査結果を出力した場合でも終了コード 1 を返します。エラー時に停止するシェルや `&&` で一括実行すると後続に進まないため、両コマンドは個別に実行して出力内容と終了コードをそれぞれ確認します。
3. [部品の比較](experiments/compatibility/)と[組み合わせ試験](experiments/pack/)で、初回導入、更新中断、復旧、別案件への影響を確かめます。
4. 対象版と依存を固定して全回帰と独立受入を行い、複数リポジトリでの検査と MCP 単体の経路をそれぞれ確認します。
5. 空の環境で、既存の作業先に接続せず開発を再開できるかを確かめます。復旧手順や未解決事項の移管を確認しても、元の環境の廃止や削除は別の判断です。
