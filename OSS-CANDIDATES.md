# OSS候補56件の用途と試験、追加の比較先21件

[製品の独立・複数リポジトリ・配備後の管理](docs/design/lifecycle.md) · [UNHARNESSのサービス提供](docs/design/service-delivery.md) · [OSSの追加比較12件](docs/design/lifecycle-oss.md) · [接続試験と追加候補2件](experiments/compatibility/README.md)

[調査精度の改善候補](docs/design/research-quality.md)　SQLite FTS5とscikit-learnを[固定事例で比較](experiments/research_quality/README.md)。問いの分解、反証、一次資料、引用の評価、Rust索引は設計参照です。

**[NVIDIA関連28件とほかの14組織18件](docs/design/vendor-oss.md)**　[公開評価と既存部品の試験](experiments/vendor_oss/README.md)で、委譲時の実効範囲、スキルの効果、検査結果の再利用、同じ物理資源への二重予約を比較しました。今回の調査分は下記のOS番号・採用件数と別集計です。

[採用要件](OSS.md) · [ロードマップ](ROADMAP.md) · [実装と検証の手順](docs/oss/chimera.md)

[追加の21件](#追加調査と比較の優先順)は、実際に組み合わせた2件と次に試す案を区別しています。以下の分類とOS番号は最初の56件に対応します。

各行は研究した機能と扱いの提案です。製品の同梱一覧や実装済みの記録とは分けて使います。名称から固定版の調査箇所、ライセンス名から同じ版の原文を開けます。採用時は対象ファイル、依存・素材、実際の配布方法まで照合します。

## 旧独自実装38件の再評価

当初の分類は移植候補2件、独自実装38件、開発限定7件、外部接続3件、依存の個別審査6件でした。独自実装を想定した38件を[キメラ開発の選択順](OSS.md#キメラ開発の選択順)で再評価しました。下表は最初に試す方法です。比較に用いる入力と採否は部品別に記録します。

| 最初の比較方法 | 件数 | 対象のOS番号 |
| --- | ---: | --- |
| ①既存再利用 | 3件 | 05・06・29 |
| ②標準利用 | 21件 | 02・03・09・13・14・18・26・28・31・32・34・35・37・40・41・43・44・52・54・55・56 |
| ③外部接続 | 10件 | 01・22・33・36・45・47・48・50・51・53 |
| ④部分抽出 | 2件 | 08・12 |
| ⑤挙動参照 | 2件 | 21・30 |
| ⑥新規開発 | 0件 | 該当なし |

**開発で先行する18件**　OS-01・02・03・09・18・28・31・32・34・35・36・37・40・41・43・44・55・56。既存の開発限定7件（07・10・15・16・17・38・39）と合わせて25件から、作業に合うものを選びます。括弧内は初回の用途です。②と③の双方に開発用があり、件数を重ねて足しません。

**[手元で先に試す組合せ](docs/oss/chimera.md)**　合流判定はGitとOPA、出所の確認はORTとin-toto、試験の選択はNx、画面の検証はPlaywrightとaxe-coreで比較します。T3 CodeとOrcaは標準機能と接続を先に検証します。

**時期**　移植は既存部品の取り込み、A〜Dは開発と受け渡しの各段階、連携は製品間の検証を指します。開発用の試行は前倒しできます。候補の一括導入を工程の条件にしません。

## UNHARNESSでの再利用先

[受入条件別の照合](experiments/independent/coverage.md)を起点に、[配役の対照試験](experiments/independent/routing.md)では工程・モデル・版で対応付けられる範囲を比較します。

OS番号は下表の調査元、F番号は[機能と受入条件](docs/design/index.md)です。同じ処理を複数の機能で使う場合も実装を一か所に置きます。比較の時期は目安です。

| 確認すること | OS番号 | 既存の責務と比較先 |
| --- | --- | --- |
| 使用量と残量の違い | 01・02・03・04 | F-018で実消費の重複を除き、F-022で提供元の残量・取得時刻と見通しを照合。取得先を替えても推計を公式値にしない |
| 最後の枠と精算 | 05・06 | F-025の同じ確保・解放で競合と再送を試す。停止未確認時の再割当はF-026で扱う |
| 画面と実行元 | 19・20・24・25 | UNCODEが一覧と操作画面を担当。F-023は作業木と保存競合、F-037は委譲先を照合。標準接続で足りれば別の実行経路を作らない |
| 切断と回答待ち | 26・32 | F-008の依頼IDに戻し、F-023で返信先を照合。表示の再取得と処理の再実行を分ける |
| 端末の再割当 | 27・28・29 | F-024で空きを確認し、F-025で担当を確保。F-026で旧担当と子処理の終了を照合 |
| 提案の独立性 | 30・31 | F-037で同じ問いへの回答と欠席を回収。公開前の本文へのアクセスと判定者の独立性をF-009・003で照合 |
| 記憶と報告 | 33・36 | F-019で適用範囲を絞り、F-039で閲覧者別に公開項目を限定。集計から原本を書き換えない |
| 改善案の評価 | 34・35 | F-034で副作用、F-035で見逃しと誤指摘、F-040で再発を比較。保存結果の再採点と再実行を区別 |
| 版と証拠からの判定 | 40・43 | [判定部品](unharness/review.ts)のF-003・007・010と[権限範囲の検査](unharness/autonomy.ts)を先に試す。記録を増やす前に不足した条件を特定 |
| 参加先とGit | 41・42 | F-004の[参加確認](unharness/membership.ts)を再利用し、F-005の実際の作業先と照合。Gitの呼出しは接続側に置く |
| 影響先と復旧 | 44・45・51 | F-031で影響先を特定。F-006の[版の照合](unharness/contract.ts)と更新・復旧先の互換性を分け、F-020で製品ごとに復旧を試す |
| MCP単独利用と精算 | 46・47・48 | F-012の単独利用でもF-009で操作権を照合し、F-008の依頼をF-029で一度だけ精算。契約の変更はF-016が扱う |

[SQLiteの最後の枠とLinuxの子処理](modules/design_cycle/README.md)は別々の試行で一部確認済みです。OS-05・28・29の再確認に使えます。実ジョブの再開とOS-06の精算は未確認です。

他担当の25件は担当先で検討します。たとえば問い合わせの再現はF-040で受け持ち、OS-50のサポート運用そのものは移管しません。[部品比較の入力例](docs/design/examples/parts.json)では候補ごとに比較する機能と版を指定できます。

## 1. 週次上限と消費の配分（6件）

| 候補と調査版 | 比較方法・担当・時期 | 先に使う範囲と判断理由 | 受入試験案 |
| --- | --- | --- | --- |
| OS-01 [CodexBar](https://github.com/steipete/CodexBar/blob/6e0c54873d4bdd5526f1d74f6cdaa2a48c86cd68/Sources/CodexBarCore/UsagePace.swift#L43-L168) · [MIT](https://github.com/steipete/CodexBar/blob/6e0c54873d4bdd5526f1d74f6cdaa2a48c86cd68/LICENSE) | **③外部接続**（開発） · UNHARNESS · B | 許可済み端末でCLIの出力を読み、提供元の残量・時刻と突合。端末差と欠測があるので、予測値は表示に限り、未反映予約は既存台帳で管理。 | 週半ばに外部アプリで消費。残量と予測を区別して更新し、短期回復後も週次を保持。 |
| OS-02 [ccusage](https://github.com/ccusage/ccusage/blob/e7c7bd150e53b876e7a13e2cecc096f0d1417e45/rust/adapters/claude/src/dedupe.rs#L50-L119) · [MIT](https://github.com/ccusage/ccusage/blob/e7c7bd150e53b876e7a13e2cecc096f0d1417e45/LICENSE) | **②標準利用**（開発） · UNHARNESS · B | ローカルの利用ログをオフライン集計し、解析器の自作を省く。親子の重複と別プロバイダの計上は操作IDで別途照合し、差があれば見積り専用に戻す。 | 同じログの再読、子の履歴継承、親2件からAGを利用。集計の増分が新規分だけか比較。 |
| OS-03 [Claude HUD](https://github.com/jarrodwatts/claude-hud/blob/34bd955b6d42937ab6f34e3bee7c6b3deeade1a7/src/stdin.ts#L118-L141) · [MIT](https://github.com/jarrodwatts/claude-hud/blob/34bd955b6d42937ab6f34e3bee7c6b3deeade1a7/LICENSE) | **②標準利用**（開発） · UNHARNESS · B | 開発端末の残量表示を標準のまま比較。丸めた表示から停止を決めず、提供元の原値と観測時刻で判定。 | 欠損・短期のみ・0%・99.6%を試し、丸めだけで停止しない。 |
| OS-04 [Codex App Server](https://github.com/openai/codex/blob/70f58da0dec950f09fa63f4c53d0e5282eb38f3e/codex-rs/app-server-protocol/src/protocol/v2/account.rs#L886-L989) · [Apache-2.0](https://github.com/openai/codex/blob/70f58da0dec950f09fa63f4c53d0e5282eb38f3e/LICENSE) | **外部接続** · UNHARNESS · B | 利用者の環境で動くApp Serverから許可済みの残量情報を取得します。本体、スキーマの複製、生成クライアントの同梱は対象外です。 | 同じ枠の重複表現、順番変更、別契約を流し、週次を誤認しない。 |
| OS-05 [Tollgate](https://github.com/sakura-sky/tollgate/blob/61b05a0baa408e3a6cf5b2cab3f29e86a692a1de/src/backends.rs#L357-L457) · [MIT](https://github.com/sakura-sky/tollgate/blob/61b05a0baa408e3a6cf5b2cab3f29e86a692a1de/LICENSE) | **①既存再利用**（既存） · UNHARNESS · C | 最後の枠と査読分は既存の予約台帳に集約。Tollgateは並行要求の比較先。別の残量台帳を設けると二重控除の照合が増える。 | 9セッションのうち2台が最後の1件を要求。成功1件、レビュー枠維持、再送・旧世代の二重控除ゼロ。 |
| OS-06 [Stub](https://github.com/ashutosh887/stub/blob/d5b66bdbdb177da6f7fd03ea071cce324fb6ed43/core/settlement.ts#L60-L149) · [MIT](https://github.com/ashutosh887/stub/blob/d5b66bdbdb177da6f7fd03ea071cce324fb6ed43/LICENSE) | **①既存再利用**（既存） · UNHARNESS · C | 既存の受付・精算記録を利用。Stubは応答消失時の対照試験に使い、同じ操作の精算先を二重に持たない。 | 応答消失後に再接続し、実消費が予約を超えたケースを一度だけ精算。 |

## 2. デザインシステムと映像部品（12件）

[隔離試験](experiments/design_system/README.md)では画面と部品の対応、テーマ、操作の観測項目を扱います。実際の表示環境やアクセシビリティの評価には別途、許可した入力と試験環境を用意してください。

| 候補と調査版 | 比較方法・担当・時期 | 先に使う範囲と判断理由 | 受入試験案 |
| --- | --- | --- | --- |
| OS-07 [react-scanner](https://github.com/moroshko/react-scanner/blob/6b787b353fa7e817d13b37f1221ae29553020795/src/scan.js#L54-L142) · [MIT](https://github.com/moroshko/react-scanner/blob/6b787b353fa7e817d13b37f1221ae29553020795/LICENSE) | **開発限定** · UNCODE · B | 社内の検査で既存UIの参照箇所を集計します。製品には自社の部品IDと利用箇所だけを渡し、解析器は含めません。 | 管理画面の基準部品・125か所を再現。variantが式のBadgeを状態未確認にする。 |
| OS-08 [shadcn/ui](https://github.com/shadcn-ui/ui/blob/b37b8de86abf8da35698ac8a0249118959330ed6/packages/shadcn/src/mcp/index.ts#L185-L408) · [MIT](https://github.com/shadcn-ui/ui/blob/b37b8de86abf8da35698ac8a0249118959330ed6/LICENSE.md) | **④部分抽出**（製品比較） · UNCODE · B | 開発ではMCPで部品を検索。既存UIで足りない状態だけ生成ソースを取り出し、テーマ・依存・出所を確認。生成物の同梱を開発ツールの利用と分ける。 | 別セッションが同じ状態を要求したとき同じ版を返し、足りない状態だけを提案。 |
| OS-09 [Storybook MCP](https://github.com/storybookjs/storybook/blob/f28921bc8ea2f416ca3c709331981dac3c91a2b8/code/lib/mcp/src/index.ts#L17-L40) · [MIT](https://github.com/storybookjs/storybook/blob/f28921bc8ea2f416ca3c709331981dac3c91a2b8/LICENSE) | **②標準利用**（開発） · UNCODE · B | Storybook MCPに隔離した自社の表示例を公開し、状態検索を再利用。非公開の例が混じる場合は対象カタログを限定。 | 回答待ちの例だけを外し、AIが未登録の状態を検出できるか確認。 |
| OS-10 [Style Dictionary](https://github.com/style-dictionary/style-dictionary/blob/539ed7f8f28d01fede11122966646a3d6011f1fe/lib/common/formats.js#L144-L179) · [Apache-2.0](https://github.com/style-dictionary/style-dictionary/blob/539ed7f8f28d01fede11122966646a3d6011f1fe/LICENSE) | **開発限定** · UNCODE · B | 自社のテーマ設定からCSS変数を生成するビルド工程に限定します。生成CSSに外部の雛形・標準テーマが入ったら再判定します。 | 管理画面のライトテーマだけを変更し、ダークと公式サイトの差分ゼロを確認。 |
| OS-11 [Radix Primitives](https://github.com/radix-ui/primitives/blob/72b4895e768dd6d54ba7e737413b0e48baad43a3/packages/react/tabs/src/tabs.tsx#L177-L231) · [MIT](https://github.com/radix-ui/primitives/blob/72b4895e768dd6d54ba7e737413b0e48baad43a3/LICENSE) | **依存を個別審査** · UNCODE · B | 管理画面の既存依存は維持して記録します。新製品はブラウザ標準の操作で試し、キーボード操作や読み上げに不足があれば必要な部品だけを比較します。 | 矢印で移動後に決定。指示の送信先と元の作業が混線しない。 |
| OS-12 [デジタル庁デザインシステム](https://github.com/digital-go-jp/design-system-example-components-react/blob/ce4f8ad575e48e58834ae292e9ad93ab2751a895/src/components/NotificationBanner/NotificationBanner.tsx) · [MIT](https://github.com/digital-go-jp/design-system-example-components-react/blob/ce4f8ad575e48e58834ae292e9ad93ab2751a895/LICENSE) | **④部分抽出**（製品比較） · UNCODE · B | 日本語の通知部品だけを切り出す。アプリ固有の復帰操作と説明は自社が担当。書体・図版・配色一式の持込みは避け、既存テーマへの影響を比較。 | スマホ幅・色なしで、何が起きていて待つか操作するかを判断できる。 |
| OS-13 [Carbon Design System](https://github.com/carbon-design-system/carbon/blob/759b4a5c24469a3167d41cd50f464b6b93a2b83a/packages/react/src/components/DataTable/DataTable.tsx#L834-L895) · [Apache-2.0](https://github.com/carbon-design-system/carbon/blob/759b4a5c24469a3167d41cd50f464b6b93a2b83a/LICENSE) | **②標準利用**（製品比較） · UNCODE · B | Reactの表部品を既存一覧と差し替えて試す。選択IDと編集状態はホストが保持。並替え時に消失する場合や読込負荷が増す場合は既存表へ戻す。 | 一覧を並べ替えても、選択対象・未保存の入力・開いていた差分が一致。 |
| OS-14 [Primer React](https://github.com/primer/react/blob/4dca8fd23d53c4b5686ac9302d999750942f2590/packages/react/src/ActionList/List.tsx#L21-L81) · [MIT](https://github.com/primer/react/blob/4dca8fd23d53c4b5686ac9302d999750942f2590/LICENSE) | **②標準利用**（製品比較） · UNCODE · B | 狭い画面のナビゲーションを標準部品で比較。Carbon案とは別々に計測し、同一用途で複数の体系を常駐させない。 | 同じ担当・同名の2セッションを切り替え、それぞれの下書きを保つ。 |
| OS-15 [Stylelint](https://github.com/stylelint/stylelint/blob/d9e259a6893b87a282644f3565f73a08111461f6/lib/rules/declaration-property-value-disallowed-list/index.mjs#L22-L57) · [MIT](https://github.com/stylelint/stylelint/blob/d9e259a6893b87a282644f3565f73a08111461f6/LICENSE) | **開発限定** · UNCODE · C | 社内CIだけで色の直書きとテーマ違反を検出します。設定やプラグインを顧客向けPackに含める場合は別に判定します。 | CSS、JSX、任意値に一つずつ同じ色を置き、検出範囲と漏れを記録。 |
| OS-16 [Playwright](https://github.com/microsoft/playwright/blob/c975143034281879780bca657414b1babcdb8468/packages/playwright/src/matchers/toMatchSnapshot.ts#L331-L407) · [Apache-2.0](https://github.com/microsoft/playwright/blob/c975143034281879780bca657414b1babcdb8468/LICENSE) | **開発限定** · 品質検証 · C | 隔離環境で画面と操作を比較します。ブラウザ本体、試験ランナー、実画面の記録を製品に含めません。 | 管理画面の月送りは既存UIの回帰試験で確認。週次カードは契約別残量と詳細の往復、返信後の復帰を確認。基準画像の自動更新を防ぐ。 |
| OS-17 [axe-core/playwright](https://github.com/dequelabs/axe-core-npm/blob/ff3a772dac499478fb0c312c8dbeaceb3dd31562/packages/playwright/src/index.ts#L151-L181) · [MPL-2.0](https://github.com/dequelabs/axe-core-npm/blob/ff3a772dac499478fb0c312c8dbeaceb3dd31562/LICENSE) | **開発限定** · 品質検証 · C | 隔離したブラウザで状態別に検査します。配信用JavaScriptへの検査コード混入や顧客向け検査パックへの転用を検出します。 | 未取得時は数値メーターを出さず、取得時はラベルと数値を確認。 |
| OS-18 [Motion Canvas](https://github.com/motion-canvas/motion-canvas/blob/7b91435c301d530351dcf5ebb91dd139c002e405/packages/player/src/main.ts#L17-L51) · [MIT](https://github.com/motion-canvas/motion-canvas/blob/7b91435c301d530351dcf5ebb91dd139c002e405/LICENSE) | **②標準利用**（開発） · 映像処理 · C | 自社の合成素材で試写・静止画生成に利用。再生条件と代替表示を比較し、プレイヤーや作例の配布は別に判断。 | 縦横の映像、通信断、動きの軽減を試し、代替静止画でも操作できる。 |

## 3. 並列開発・編集・端末切替（11件）

| 候補と調査版 | 比較方法・担当・時期 | 先に使う範囲と判断理由 | 受入試験案 |
| --- | --- | --- | --- |
| OS-19 [T3 Code](https://github.com/pingdotgg/t3code/blob/7d83e0cad934e53da313b1e4e410695d9706669d/apps/mobile/src/state/threads.ts#L30-L94) [関連箇所](https://github.com/pingdotgg/t3code/blob/7d83e0cad934e53da313b1e4e410695d9706669d/apps/server/src/auth/RpcAuthorization.ts#L53-L70) · [MIT](https://github.com/pingdotgg/t3code/blob/7d83e0cad934e53da313b1e4e410695d9706669d/LICENSE) | **移植候補** · UNCODE・UNHARNESS · B | 標準接続を先に試し、必要なら一覧・詳細の状態管理と購読権限に移植を限定します。実行の起点は各セッションで一つに保ちます。 | 9件のうち1件だけをスマホで再開。残り8件の処理と実行IDは維持。 |
| OS-20 [Orca](https://github.com/stablyai/orca/blob/5a2408883302b8630fb6552c7cfda6ee25221fda/src/main/runtime/workspaces/task-folder/task-folder-git.ts#L154-L255) [関連箇所](https://github.com/stablyai/orca/blob/5a2408883302b8630fb6552c7cfda6ee25221fda/src/renderer/src/components/editor/combined-diff/review-controls/use-combined-diff-section-save.ts#L54-L113) · [MIT](https://github.com/stablyai/orca/blob/5a2408883302b8630fb6552c7cfda6ee25221fda/LICENSE) | **移植候補** · UNCODE・UNHARNESS · B | 作業木の作成と失敗時の復元、保存直前の版照合を候補にします。端末をまたぐ競合は書込先でも検査し、両者の差分を残します。 | 異なる3つの開始版、3本目の失敗、別端末の先行保存で上書きや残骸がない。 |
| OS-21 [Agent Orchestrator](https://github.com/OrchestratorInc/agent-orchestrator/blob/3ae5278e326676aa4d1bddac9fce99566d482b9c/packages/mobile/lib/sessionStatus.ts#L21-L43) · [Apache-2.0](https://github.com/OrchestratorInc/agent-orchestrator/blob/3ae5278e326676aa4d1bddac9fce99566d482b9c/LICENSE) | **⑤挙動参照**（挙動比較） · UNCODE · B | 終了と要対応が同時に成立する例を状態表示の試験に移す。異常終了が完了に埋もれ得るため判定式は流用せず、T3の観測と受領を照合。 | 失敗、入力待ち、レビュー待ち、正常終了を混在させる。失敗終了を要確認に残す。 |
| OS-22 [VS Code OSS](https://github.com/microsoft/vscode/blob/adfa637f994f9d84133408e72f0ecb6760c99a94/src/vs/base/browser/ui/grid/grid.ts#L612-L630) · [MIT](https://github.com/microsoft/vscode/blob/adfa637f994f9d84133408e72f0ecb6760c99a94/LICENSE.txt) | **③外部接続**（接続） · UNCODE · B | T3の予備としてエディタの既存機能を利用。配置の復元と実行IDを照合し、別の作業を起動しない。Code-OSSのソースと配布アプリを区別。 | 9面から1面に拡大し元に戻す。並び、未送信文、スクロール位置を維持。 |
| OS-23 [Monaco Editor](https://github.com/microsoft/monaco-editor/blob/0418f2436ebd5e7af507e42d78d060091d3d8b80/website/src/website/data/playground-samples/creating-the-diffeditor/hello-diff-world/sample.js) · [MIT](https://github.com/microsoft/monaco-editor/blob/0418f2436ebd5e7af507e42d78d060091d3d8b80/LICENSE.txt) | **依存を個別審査** · UNCODE · B | まず外部エディタ連携と簡易差分表示を試します。画面内編集に不足がある場合だけ、ワーカー・言語定義・フォントを含めて別途比較します。 | 差分のタブを閉じても実行は継続し、同名ファイルを開いてもリポを誤らない。 |
| OS-24 [OpenCode](https://github.com/anomalyco/opencode/blob/c7c3e6b526209ddf4973c8b9d75eff16c360d1ae/packages/core/src/session.ts#L385-L435) · [MIT](https://github.com/anomalyco/opencode/blob/c7c3e6b526209ddf4973c8b9d75eff16c360d1ae/LICENSE) | **外部接続** · UNHARNESS · B | 本人が認証した実行端末にT3の標準接続を通じて接続します。実行ファイルの再配布や契約枠の再販は含めません。 | 親の途中から分岐し、子だけ再開して親の作業状態と消費を二重計上しない。 |
| OS-25 [ACP TypeScript SDK](https://github.com/agentclientprotocol/typescript-sdk/blob/757d4abe4a7486dd60302bbd148b746ab0c99644/src/v1/stable/methods.ts#L11-L40) · [Apache-2.0](https://github.com/agentclientprotocol/typescript-sdk/blob/757d4abe4a7486dd60302bbd148b746ab0c99644/LICENSE) | **依存を個別審査** · UNHARNESS · B | T3の標準経路で扱えないエージェントに限り、公開仕様への対応とSDK採用を比較します。SDKの一部だけを移しません。 | 復帰機能を持たない相手に再開を要求し、再起動や自動承認がない。 |
| OS-26 [PartyServer](https://github.com/cloudflare/partykit/blob/f0a2e97d233f24545b2648aec2ed6a191e11074e/packages/partyserver/src/index.ts#L582-L627) · [ISC](https://github.com/cloudflare/partykit/blob/f0a2e97d233f24545b2648aec2ed6a191e11074e/LICENSE) | **②標準利用**（製品比較） · UNHARNESS · C | WorkersとDurable Objectsを使う構成に限り接続の休止・復帰に利用。差分番号と冪等性は共通受付で担い、ローカル版からは外せるようにする。 | 待機・切断・復帰後に最後の受信番号から差分を取得し、操作を再発行しない。 |
| OS-27 [psutil](https://github.com/giampaolo/psutil/blob/6cd3813ef66d6f71b7cad24f8d2a731b5a2ee50c/psutil/__init__.py#L2447-L2488) · [BSD-3-Clause](https://github.com/giampaolo/psutil/blob/6cd3813ef66d6f71b7cad24f8d2a731b5a2ee50c/LICENSE) | **依存を個別審査** · UNHARNESS · C | 端末資源はOSの標準機能を優先します。複数OSで必要な精度を満たせない場合に限り、ネイティブ部品も含めて比較します。 | 片方が高負荷・もう片方が未接続のとき、無断のクラウド移行ゼロ。 |
| OS-28 [Temporal TS Samples](https://github.com/temporalio/samples-typescript/blob/aa9957ad2be8955df864ab66f3cd9910fbb1e6ba/worker-specific-task-queues/src/workflows.ts) · [MIT](https://github.com/temporalio/samples-typescript/blob/aa9957ad2be8955df864ab66f3cd9910fbb1e6ba/LICENSE) | **②標準利用**（開発） · UNHARNESS · C | Temporalのサンプルを隔離実行して再試行を比較。本体の採用とは別に扱い、受領不明での再実行を検出。追加の常駐基盤は前提にしない。 | 実行開始直後に応答を失わせ、他方が同じ依頼を勝手に開始しない。 |
| OS-29 [GitHub Actions Runner](https://github.com/actions/runner/blob/55f52e57985ab40b2bce0e5747564787525abaae/src/Runner.Worker/JobExtension.cs#L893-L937) · [MIT](https://github.com/actions/runner/blob/55f52e57985ab40b2bce0e5747564787525abaae/LICENSE) | **①既存再利用**（既存） · UNHARNESS · C | 既存Actionsの後処理とローカル実行管理を照合。既存ジョブの記録を使い、観測のために新しいRunnerを登録しない。 | 子だけ残る異常終了とPCの再起動を混ぜ、回収対象と例外を記録。 |

## 4. 独立提案・監査・自己改善（7件）

| 候補と調査版 | 比較方法・担当・時期 | 先に使う範囲と判断理由 | 受入試験案 |
| --- | --- | --- | --- |
| OS-30 [OpenReview Python](https://github.com/openreview/openreview-py/blob/3475a69597a0f64d7975696d68cb1f61765c0338/openreview/stages/venue_stages.py#L711-L822) · [MIT](https://github.com/openreview/openreview-py/blob/3475a69597a0f64d7975696d68cb1f61765c0338/LICENSE) | **⑤挙動参照**（挙動比較） · UNHARNESS · C | 公開前後の閲覧範囲だけを独立提案の試験に反映。実際の回答は外へ出さず、親子・共同作成者の判定は自社で保持。 | ショート担当が先に提出。長尺担当と中央AIに本文が漏れず、未提出件数だけが分かる。 |
| OS-31 [Microsoft Agent Framework](https://github.com/microsoft/agent-framework/blob/7e23e3f1c7e8ef2f19169da71cc72cba02974731/python/packages/orchestrations/agent_framework_orchestrations/_concurrent.py#L391-L447) · [MIT](https://github.com/microsoft/agent-framework/blob/7e23e3f1c7e8ef2f19169da71cc72cba02974731/LICENSE) | **②標準利用**（開発） · UNHARNESS · C | 模擬担当による並列配信と回答集約に利用。欠席と期限切れを比較し、運用中の指揮役と二重に起動させない。 | ショート・長尺・分析へ同じ問いを出し、未回答者がいても締切時に欠落を明示する。 |
| OS-32 [LangGraph](https://github.com/langchain-ai/langgraph/blob/88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e/libs/langgraph/langgraph/types.py#L976-L1014) · [MIT](https://github.com/langchain-ai/langgraph/blob/88bcebd3ffcc98d1ddc0ec80ce65283b8f43e99e/LICENSE) | **②標準利用**（開発） · UNHARNESS · B | 中断・再開を隔離したグラフで再生し、既存の再開処理と比較。再開時に繰り返される処理と重複した外部作用を区別。 | 二重返信、古い版への返信、再接続を試し、当該作業だけ一度再開する。 |
| OS-33 [QMD](https://github.com/tobi/qmd/blob/efce8a2f0e4a4e0a7de00757e1dd4c786691d779/src/store.ts#L5325-L5392) · [MIT](https://github.com/tobi/qmd/blob/efce8a2f0e4a4e0a7de00757e1dd4c786691d779/LICENSE) | **③外部接続**（接続） · UNHARNESS · B | 読取専用の限定索引を別プロセスで検索。権限・期限による絞り込みは索引作成前と結果の返却時に行い、古い索引が残れば切り離す。 | 失効した指示、同名の別顧客、未公開案が検索に出ず、索引削除後も再生成できる。 |
| OS-34 [GEPA](https://github.com/gepa-ai/gepa/blob/a1c0d0339aaac1b547448c3b7f0aa7eab63ecc47/src/gepa/proposer/reflective_mutation/reflective_mutation.py#L443-L513) · [MIT](https://github.com/gepa-ai/gepa/blob/a1c0d0339aaac1b547448c3b7f0aa7eab63ecc47/LICENSE) | **②標準利用**（開発） · UNHARNESS · C | 保存した失敗例で改善案を生成し、未使用の例で現行と比較。再発や誤停止が増えた案は採用せず、運用規則を自動変更しない。 | 学習に使わなかった失敗例で再発と過剰停止を比較。悪化した案を戻す。 |
| OS-35 [Inspect AI](https://github.com/UKGovernmentBEIS/inspect_ai/blob/ef09b2f55b323ee7e833c0f687983244a60c8797/src/inspect_ai/_eval/score.py#L129-L175) · [MIT](https://github.com/UKGovernmentBEIS/inspect_ai/blob/ef09b2f55b323ee7e833c0f687983244a60c8797/LICENSE) | **②標準利用**（開発） · UNHARNESS · C | 保存ログを再採点し、同条件での再実行と別に記録。採点器の版と未評価例を残し、評価結果を独立承認の代用にしない。 | 見逃し・誤指摘・原価・再介入を並べ、再採点と再実行の違いを記録。 |
| OS-36 [OpenTelemetry Collector Contrib](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/ff08c14196120fdd8fb097a42eb38a49d69b7e38/processor/redactionprocessor/processor.go#L295-L358) · [Apache-2.0](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/ff08c14196120fdd8fb097a42eb38a49d69b7e38/LICENSE) | **③外部接続**（開発） · UNHARNESS · B | ローカルのCollectorに合成イベントだけを送り、入れ子の値を含む除去・集約を試す。転送前の項目制限は送信側にも残し、外部出力を使わない。 | 疑似秘密を含む失敗を発生させ、中央・通知・ログには許可済み項目だけが残る。 |

## 5. 移植・複数リポジトリ・CI（9件）

| 候補と調査版 | 比較方法・担当・時期 | 先に使う範囲と判断理由 | 受入試験案 |
| --- | --- | --- | --- |
| OS-37 [OSS Review Toolkit](https://github.com/oss-review-toolkit/ort/blob/ff998755f69e9dd7f6778214c633dd31c37cf644/analyzer/src/main/kotlin/Analyzer.kt#L74-L164) · [Apache-2.0](https://github.com/oss-review-toolkit/ort/blob/ff998755f69e9dd7f6778214c633dd31c37cf644/LICENSE) | **②標準利用**（開発） · 移植担当 · 移植 | ORTの解析結果と配布物の実測を照合。依存一覧の作成を再利用し、コピー・生成コード・間接依存・表示漏れは別に照合。 | 変換後のPackに残した帰属と、除去すべき旧設定を別の一覧で照合。 |
| OS-38 [jscodeshift](https://github.com/meta/jscodeshift/blob/e44815232acb1ef312dfc144dcbc44e2c94a0d7c/src/testUtils.js#L14-L80) · [MIT](https://github.com/meta/jscodeshift/blob/e44815232acb1ef312dfc144dcbc44e2c94a0d7c/LICENSE) | **開発限定** · 移植担当 · 移植 | 隔離した一時変換で構文を識別します。変換規則を自作し、変換器と作例は移管せず、出力に含まれた外部コードを確認します。 | 2回変換して差分ゼロ。配布物を再生成しても旧URLが復活しない。 |
| OS-39 [Undici MockAgent](https://github.com/nodejs/undici/blob/3f77db5273662f2e50796c5cb58f8352e2d8ad98/lib/mock/mock-agent.js#L133-L159) · [MIT](https://github.com/nodejs/undici/blob/3f77db5273662f2e50796c5cb58f8352e2d8ad98/LICENSE) | **開発限定** · 移植担当 · 移植 | 試験中だけ旧接続先への要求を観測します。模擬通信の設定やテスト用モジュールは配布物から除きます。 | 旧URL要求を意図的に1件発生させる負例と、修正後の試行ゼロを確認する。 |
| OS-40 [in-toto](https://github.com/in-toto/in-toto/blob/e352b43ad7cb8915d84c36d791aa61346152a0a3/in_toto/verifylib.py#L1190-L1210) · [Apache-2.0](https://github.com/in-toto/in-toto/blob/e352b43ad7cb8915d84c36d791aa61346152a0a3/LICENSE) | **②標準利用**（開発） · UNHARNESS · A | in-totoで工程の入力と成果物の対応を検証。記録の欠落・すり替えを試し、判定者の独立性と撤回の確認は既存の発行元が担当。 | 入力版の差し替え、自己承認、欠けた証拠を検出。更新失敗時は旧版から再起動。 |
| OS-41 [Android Repo](https://github.com/GerritCodeReview/git-repo/blob/c3060840ef53b2eedffe54efaf1861e83e62bea0/manifest_xml.py#L1984-L2021) · [Apache-2.0](https://github.com/GerritCodeReview/git-repo/blob/c3060840ef53b2eedffe54efaf1861e83e62bea0/LICENSE) | **②標準利用**（開発） · UNHARNESS · B | 固定したマニフェストから複数リポジトリを隔離展開。実HEADと既存の参加確認を突合し、通常の単一リポジトリ利用には追加しない。 | 単独宣言、片側登録、1 MB超の共有仕様、1リポだけ開始版違いを試す。 |
| OS-42 [Git](https://github.com/git/git/blob/dec13ab65fd1479d0d70a320aeac692fd289dcf2/builtin/merge-tree.c#L422-L492) · [GPL-2.0（例外はファイル別）](https://github.com/git/git/blob/dec13ab65fd1479d0d70a320aeac692fd289dcf2/COPYING) | **外部接続** · UNHARNESS · B | 利用先にあるGitを外部コマンドとして呼びます。実行ファイル、関連部品、インストーラを同梱する場合は再審査します。 | 利用側の先行マージを拒否。履歴中の旧版は警告。通信断で照合不能なら保留。 |
| OS-43 [Open Policy Agent](https://github.com/open-policy-agent/opa/blob/ab50890b98a0c438b2280aba94401907c590f5f9/v1/rego/rego.go#L609-L640) · [Apache-2.0](https://github.com/open-policy-agent/opa/blob/ab50890b98a0c438b2280aba94401907c590f5f9/LICENSE) | **②標準利用**（開発） · UNHARNESS · A | OPAで現行規則を別に評価し、判定漏れと誤停止を比較。入力版・規則版・根拠を残す。判定器自身への権限付与や自動承認は行わない。 | 週次配分を独自の日次件数へ変えた場合に検知。権限や課金変更は軽微な修正でも深い検証に戻す。 |
| OS-44 [Nx](https://github.com/nrwl/nx/blob/c357c3821cb31d47db12237abb088149690a7327/packages/nx/src/project-graph/affected/affected-project-graph.ts#L43-L114) · [MIT](https://github.com/nrwl/nx/blob/c357c3821cb31d47db12237abb088149690a7327/LICENSE) | **②標準利用**（開発） · UNHARNESS · B | Nxの影響範囲と全件検査を比較。Python・設定・生成元も関係を定義し、未知の差分や欠落時は全件へ戻す。既存リポジトリの再編を前提にしない。 | 共通修正でMCP・UNCODEだけを抽出。依存を故意に外したときに全回帰へ戻る。 |
| OS-45 [Pact Broker](https://github.com/pact-foundation/pact_broker/blob/26a16aca8e03a567214af8e4fcbda1d76ab5c484/lib/pact_broker/matrix/service.rb#L21-L50) · [MIT](https://github.com/pact-foundation/pact_broker/blob/26a16aca8e03a567214af8e4fcbda1d76ab5c484/LICENSE.txt) | **③外部接続**（接続） · UNHARNESS · B | 隔離したBrokerで新旧4組の検証結果を照合。契約互換性と実配備の受領を分け、復旧先の記録が欠ければその組だけ再検証。 | 新旧4通りの組み合わせを作り、復旧先だけ非互換の例を出荷前に止める。 |

## 6. MCP単体提供・契約・サポート（5件）

| 候補と調査版 | 比較方法・担当・時期 | 先に使う範囲と判断理由 | 受入試験案 |
| --- | --- | --- | --- |
| OS-46 [MCP TypeScript SDK](https://github.com/modelcontextprotocol/typescript-sdk/blob/be37b5cdb5842d3ba256162956489f1fdc06ab3a/examples/ext-tasks/server.ts#L23-L85) · [Apache-2.0・旧MIT混在](https://github.com/modelcontextprotocol/typescript-sdk/blob/be37b5cdb5842d3ba256162956489f1fdc06ab3a/LICENSE) | **依存を個別審査** · UNHARNESS · B | 公開仕様から依頼・進捗・取消・再照会を設計します。互換性の維持にSDKが必要なら配布版のMITとApacheの適用範囲を確認します。 | UNCODEで開始、プロセス再起動後にMCPから照会。結果・根拠・未検証・利用量が一致。 |
| OS-47 [OpenFGA](https://github.com/openfga/openfga/blob/aba82634ceb31e8bde33b9a07c4f176b37290e7d/pkg/server/commands/check_command.go) · [Apache-2.0](https://github.com/openfga/openfga/blob/aba82634ceb31e8bde33b9a07c4f176b37290e7d/LICENSE) | **③外部接続**（接続） · UNHARNESS · B | 隔離した認可モデルに合成データで照会。契約越境・失効の反映を測り、実行直前の再確認と操作の受領はホストに残す。 | 2顧客でIDの入れ替え、契約失効、読み取りから書き込みへの切替を試して拒否。 |
| OS-48 [OpenMeter](https://github.com/openmeterio/openmeter/blob/bfd4a5229165bf4eb17c630a4aace0195718bbaa/openmeter/ingest/dedupe.go) · [Apache-2.0](https://github.com/openmeterio/openmeter/blob/bfd4a5229165bf4eb17c630a4aace0195718bbaa/LICENSE) | **③外部接続**（接続） · UNHARNESS · C | 匿名の試験イベントで使用量の集計を比較。再送の識別、利用者の同意、枠の確保と精算は共通台帳に集約。実請求にはつながない。 | MCP単体を残してUNCODEのみ失効。ローカル処理の再送で有料実行を増やさない。 |
| OS-49 [Stripe Node SDK](https://github.com/stripe/stripe-node/blob/82fcffbb9d570af555a919c449a485c17cbbf265/src/Webhooks.ts#L155-L216) · [MIT](https://github.com/stripe/stripe-node/blob/82fcffbb9d570af555a919c449a485c17cbbf265/LICENSE) | **依存を個別審査** · 契約管理 · C | 決済処理は保守されている公式SDKをサーバー内で使う案を優先審査します。署名検証を自作せず、クライアントに同梱しません。 | テストデータで重複・逆順・応答消失・同意なしを試す。実請求は行わない。 |
| OS-50 [Chatwoot](https://github.com/chatwoot/chatwoot/blob/d372548ec7fdbe71ca9a31fa50513a2578a28e39/app/listeners/automation_rule_listener.rb#L20-L45) · [通常部MIT・企業向けと第三者部分は別](https://github.com/chatwoot/chatwoot/blob/d372548ec7fdbe71ca9a31fa50513a2578a28e39/LICENSE) | **③外部接続**（接続） · 運用担当 · C | 通常版の隔離先で架空の問い合わせを処理。製品版と実行IDだけで追跡を比較し、企業向け機能・第三者部分・顧客情報を試行から外す。 | 再問い合わせ率、見逃し、100契約当たりの有人時間、技能別工数を比較し、委託判断の材料にする。 |

## 7. 配備・復旧・事業効果（6件）

| 候補と調査版 | 比較方法・担当・時期 | 先に使う範囲と判断理由 | 受入試験案 |
| --- | --- | --- | --- |
| OS-51 [Argo Rollouts](https://github.com/argoproj/argo-rollouts/blob/0c1c2cd923e07bb3b64cd8f3c0d61d8a66198d32/rollout/analysis.go#L152-L172) · [Apache-2.0](https://github.com/argoproj/argo-rollouts/blob/0c1c2cd923e07bb3b64cd8f3c0d61d8a66198d32/LICENSE) | **③外部接続**（接続） · UNHARNESS · C | Kubernetesを採用済みの検証先でだけ段階配備と復旧を比較。製品間の互換性は別に照合し、比較用のクラスタを必須にしない。 | 2製品の片方のみ失敗。互換なら片方だけ復旧し、応答なしなら実版照合まで全体を完了にしない。 |
| OS-52 [electron-updater](https://github.com/electron-userland/electron-builder/blob/acc9f458ec821e5b8a563a0b8abc279de1e241d8/packages/electron-updater/src/AppUpdater.ts#L863-L882) · [MIT](https://github.com/electron-userland/electron-builder/blob/acc9f458ec821e5b8a563a0b8abc279de1e241d8/LICENSE) | **②標準利用**（製品比較） · UNCODE · D | Electron配布を選ぶ場合に更新ライブラリを比較。配布率の不正値は呼出し前に除き、適用対象、設定保持と旧版への復旧を照合。 | 配布率が不正な場合と更新中断を試し、設定と作業記録を保ったまま旧版に戻す。 |
| OS-53 [Alertmanager](https://github.com/prometheus/alertmanager/blob/448acfea2e7a9ac15e4b2d678a7e5e6e552e1700/dispatch/dispatch.go#L681-L709) · [Apache-2.0](https://github.com/prometheus/alertmanager/blob/448acfea2e7a9ac15e4b2d678a7e5e6e552e1700/LICENSE) | **③外部接続**（接続） · 運用担当 · C | 外部送信を止めた隔離先で通知をまとめる。製品・版・原因をキーに分離し、個々の記録へ戻れない集約は使わない。 | 複数セッションの同じ障害を1件に束ね、別バージョンでの再発を独立に追える。 |
| OS-54 [OpenTimelineIO](https://github.com/AcademySoftwareFoundation/OpenTimelineIO/blob/8d601ce3c8591942306ffb65d46acddec9c6fb7b/src/opentimelineio/timeline.h#L36-L92) · [Apache-2.0](https://github.com/AcademySoftwareFoundation/OpenTimelineIO/blob/8d601ce3c8591942306ffb65d46acddec9c6fb7b/LICENSE.txt) | **②標準利用**（製品比較） · 映像処理 · 連携 | タイムライン変換に標準ライブラリを試す。素材ID・編集範囲は自社で対応付け、往復で失う情報を確認して未対応形式は現行経路に戻す。 | 同じ素材から縦横の別版を作り、一方の6コマ変更がどの表示先へ届くか確認。 |
| OS-55 [OpenLineage](https://github.com/OpenLineage/OpenLineage/blob/96a9e54ebd0b3fc9f2a2a0b2753afbae7c028211/spec/OpenLineage.json#L28-L70) · [Apache-2.0](https://github.com/OpenLineage/OpenLineage/blob/96a9e54ebd0b3fc9f2a2a0b2753afbae7c028211/LICENSE) | **②標準利用**（開発） · 共通基盤 · 連携 | 標準イベントで処理と成果物を試験記録に出力。自社の実行IDと版を対応付け、逆引きできない変換は履歴の原本にしない。 | 同じ作品の試作から試写・観測まで逆引きし、制作上の制約を開発Issueへ返せる。 |
| OS-56 [MLflow](https://github.com/mlflow/mlflow/blob/fccb4e3903f4c1553b8c07a54bd6743d72b07c37/mlflow/tracking/client.py#L2350-L2400) · [Apache-2.0](https://github.com/mlflow/mlflow/blob/fccb4e3903f4c1553b8c07a54bd6743d72b07c37/LICENSE.txt) | **②標準利用**（開発） · 分析 · 連携 | ローカルの試行記録と比較表示を利用。仮説、条件、成果物の版をひも付け、計測不備と施策変更の判断は評価担当に残す。 | ショートから長尺への遷移不振を2ケースで再現し、計測修正と施策変更へ分岐。 |

## 追加調査と比較の優先順

2026年12月24日　[組合せの結果](experiments/reuse/README.md)・[各機能の残作業](docs/design/reuse.md)

既存56件に含まれない21件の比較先です。設計手法50件・基盤18件とは用途を分けました。下表は調査した版とライセンス原文の入口です。配布物への追加や採用は0件です。依存先、生成物、表示、監査は採用する構成で[採用条件](OSS.md)に沿って確認します。

[組合せ試験](experiments/reuse/README.md)では次の範囲まで比較しました。下記の版は実行したパッケージです。下表の調査先コミットと同一だとは仮定しません。

1. **実行した10候補**　前回のMCP Python SDK・LiteQueueに加え、actionlint 1.7.12、MCP Inspector CLI 2.20.0、ast-grepのPython版0.51.4、Ruff 0.17.8、Biome 2.6.12、Node-Casbin 5.51.1、jsonschema 4.26.0、SQLGlot 30.41.0を使用。Casbinは比較用にPython版1.43.0でも別の入力を照合しました。実行した候補を数える際は同一方針の言語違いを重複させません。
2. **定義のみを照合した1候補**　stripe-mock 0.208.0に同梱の[入力定義で2操作を検査](experiments/reuse/LEDGER.md)。HTTP動作や決済成立は未確認です。
3. **残り10候補**　現行の機構で不足が残る部分から比較。新しい依存を初期構成に加えません。

開発時はactionlintと実行予定の必須検査一覧を併用し、相互接続にはInspector CLIを優先します。既存案件に整形器があれば再利用します。ast-grepとSQLGlotは構成復元の候補収集に限定し、取りこぼしを実行時の観測と照合します。今回の完全一致権限表で足りる範囲ではCasbinを追加しません。受付にはSQLiteの記録を使い、LiteQueueを実行枠の管理には使いません。

### 実行・配布・接続

| 固定版と利用条件 | 扱い・時期 | 機能・受入 | 使える部分と自社に残す判断 | 反例と見送り条件 |
| --- | --- | --- | --- | --- |
| [actionlint](https://github.com/rhysd/actionlint/blob/011a6d15e749bb3f2d771eed9c7aa0e7e3e10ee7/README.md#L9-L18)・[MIT](https://github.com/rhysd/actionlint/blob/011a6d15e749bb3f2d771eed9c7aa0e7e3e10ee7/LICENSE.txt) | 開発限定・A | F-001・007／AT-01・07 | 生成したGitHub Actionsの構文・式・ジョブ依存を実行前に検査。対象版と必須検査の妥当性は判定側に残す | 欠けた依存と正常な並列化案を比較。誤検知や準備時間が増す範囲は既存検査を維持 |
| [tuf-js](https://github.com/theupdateframework/tuf-js/blob/57b288fbc27ffe549b08afc5ca44283097cc2f5d/examples/client/client.ts#L29-L54)・[MIT](https://github.com/theupdateframework/tuf-js/blob/57b288fbc27ffe549b08afc5ca44283097cc2f5d/LICENSE) | 比較・A | F-002／AT-02 | 更新対象のメタデータ取得と検証を比較。Cosignによる成果物照合とは別に、更新先の選定を扱う。旧版・設定・未決操作の復元は自社で行う | 期限切れや古い配信を拒否し、承認済みの復旧先は使えるか試す。既存の配信経路で満たせれば追加不要 |
| [LiteQueue](https://github.com/litements/litequeue/blob/9e286af166f1c483057e28ab5fb45e1c38943f21/README.md#L98-L150)・[MIT](https://github.com/litements/litequeue/blob/9e286af166f1c483057e28ab5fb45e1c38943f21/LICENSE) | 隔離試験・B | F-008・025・026／AT-09・10・32・33 | SQLiteで同一キー再送と別内容の競合、旧担当からの更新拒否を比較。顧客・案件ごとのキー範囲、実行終了と精算は別に照合 | 削除後はキーが失効し、待ち件数は実行中を含まない。期限を超えて子が生存する例で再割当や二重実行が起きる案を除く。製品にPython実行環境を追加しない |
| [MCP Inspector CLI](https://github.com/modelcontextprotocol/inspector/blob/635d44578c626287ecc31344199f28aaa1372c36/clients/cli/README.md#L29-L78)・[Apache-2.0移行中・一部MIT・文書CC BY 4.0](https://github.com/modelcontextprotocol/inspector/blob/635d44578c626287ecc31344199f28aaa1372c36/LICENSE) | 開発限定・B | F-007・008・012／AT-07・09・15 | 別クライアントから標準入出力とHTTPで一覧・呼出しを試す。既存の仕様適合試験を補い、契約と依頼IDは本体で照合 | 同一依頼を別入口で再送。起動が重複する案は除外。既存の適合試験だけで同じ差を検出できれば追加不要 |
| [Octokit Webhooks](https://github.com/octokit/webhooks.js/blob/cc2c8f388e0841386027a7454102c3928270b99b/README.md#L217-L301)・[MIT](https://github.com/octokit/webhooks.js/blob/cc2c8f388e0841386027a7454102c3928270b99b/LICENSE.md) | 比較・B | F-038・039／AT-47・48・57 | 受信先が既にある場合はGitHub通知の検証と振り分けで空の巡回を減らす。欠番復元・再通知抑制・最新PRの判定は本体で行う | 通知の重複、逆順、欠落を投入し、元のPRと突合。受信のためだけに常駐サーバーが必要なら差分照会を維持 |
| [Octokit Throttling](https://github.com/octokit/plugin-throttling.js/blob/eb4215edcd97f20ade800b18d964bf798e0d70b7/README.md#L49-L77)・[MIT](https://github.com/octokit/plugin-throttling.js/blob/eb4215edcd97f20ade800b18d964bf798e0d70b7/LICENSE) | 条件付き・B | F-038・039／AT-47・48 | 既存のOctokit利用先でGitHub APIの制限別に再照会を調整。AIの週次枠とは分け、書込み結果不明時は元記録を照合 | 取得不能を空振りとせず、再試行で二重投稿しないことを確認。読取の待機だけで足りる場合は追加不要 |
| [Node-Casbin](https://github.com/apache/casbin-node-casbin/blob/baa49db4877825123f4ff7415fd8093360e98c54/examples/rbac_with_domains_model.conf#L1-L14)・[Apache-2.0](https://github.com/apache/casbin-node-casbin/blob/baa49db4877825123f4ff7415fd8093360e98c54/LICENSE) | 条件付き・B | F-009／AT-11・12 | 案件別の役割と対象・操作の照合をローカルで比較。OpenFGAとの二重判定を避け、委任の連鎖・契約失効・承認の独立性は本体に残す | 同名の別顧客、失効直後、閲覧から書込みへの変更を試す。既存の権限表で足りる場合や古い権限が残る案は見送る |
| [Execa](https://github.com/sindresorhus/execa/blob/6f856d55bd3ea8b3f240a7fc4502d2ac50697eec/docs/termination.md#L185-L214)・[MIT](https://github.com/sindresorhus/execa/blob/6f856d55bd3ea8b3f240a7fc4502d2ac50697eec/license) | 条件付き・C | F-026／AT-33 | WindowsとUnixの子孫プロセス停止を比較。停止要求の送出だけを候補とし、終了確認・資源解放・精算は別に判定 | 親だけ終了、別のプロセス群へ移った子、PID再利用を隔離試験。停止成功の返値だけで再割当する案は除外。標準機能で十分なら採らない |
| [stripe-mock](https://github.com/stripe/stripe-mock/blob/0f445c21a37e61a8c56382ff6e4c5afafbb5cb09/README.md#L26-L60)・[MIT](https://github.com/stripe/stripe-mock/blob/0f445c21a37e61a8c56382ff6e4c5afafbb5cb09/LICENSE) | 開発限定・C | F-016・029／AT-20・37 | 契約管理側でStripeに送る項目と型を検査。利用権の失効、同意と一度だけの精算は本体と契約管理側で突合 | 異常な入力を試す。状態を保持せず、決済失敗や二重請求の検証には使えない。既存SDKの試験と重なる場合は追加不要 |

### 契約・構成復元・試験

| 固定版と利用条件 | 扱い・時期 | 機能・受入 | 使える部分と自社に残す判断 | 反例と見送り条件 |
| --- | --- | --- | --- | --- |
| [MCP Python SDK v1.29.0](https://github.com/modelcontextprotocol/python-sdk/blob/98b7159cb89274964055d2c016e3360a551280d0/README.md)・[MIT](https://github.com/modelcontextprotocol/python-sdk/blob/98b7159cb89274964055d2c016e3360a551280d0/LICENSE) | 隔離試験・B | F-007・008・012／AT-07・09・15 | 実際のstdioで工程計画と再送を検査済み。既設計のTypeScript版と別系統のクライアントとして使える。操作権・実行・精算は本体が担当 | 同じIDで別内容、契約失効、サーバー再起動を追加比較。製品に2言語の常駐サーバーを持ち込まない |
| [jsonschema](https://github.com/python-jsonschema/jsonschema/blob/2ab7295d3b30a1d3d096672800eceef7aaa78306/README.rst)・[MIT](https://github.com/python-jsonschema/jsonschema/blob/2ab7295d3b30a1d3d096672800eceef7aaa78306/COPYING) | 開発限定・B | F-006・007／AT-06・07 | 公開する入力と結果の形式を別言語で確認。MCPの構造化結果が欠ける例を検出。対象版や有効な権限までは証明できない | 既存の型検査で同じ逸脱を捕捉できれば追加しない。未取得の外部参照を勝手に解決しない |
| [oasdiff](https://github.com/oasdiff/oasdiff/blob/b8a67e667ce1359fa879a9650febc33b6400847f/docs/BREAKING-CHANGES.md)・[Apache-2.0](https://github.com/oasdiff/oasdiff/blob/b8a67e667ce1359fa879a9650febc33b6400847f/LICENSE) | 条件付き・B | F-006・020／AT-06・25 | OpenAPIを使う製品間だけで更新先と復旧先の仕様差を比較。実際の互換性と挙動は既存の契約試験で確認 | 旧版だけ失敗する例で評価。MCPしかない案件やOpenAPIを新たに手書きする必要がある案件では見送る |
| [Tree-sitter](https://github.com/tree-sitter/tree-sitter/blob/d9abfc61a2858cd160c6cd64c7f365ba5050791d/README.md)・[MIT](https://github.com/tree-sitter/tree-sitter/blob/d9abfc61a2858cd160c6cd64c7f365ba5050791d/LICENSE) | 条件付き・A | F-044・031／AT-53・55 | 構文木から静的な呼出しや設定箇所を抽出する案。実経路や共有DBの同一性は観測で補う | 構文エラー・動的ロード・別名を混ぜる。言語別文法の版・費用・条件も確認。標準解析で足りれば不要 |
| [ast-grep](https://github.com/ast-grep/ast-grep/blob/eea30388bb8c7c4960aecc0b8f149e5677606cfe/README.md)・[MIT](https://github.com/ast-grep/ast-grep/blob/eea30388bb8c7c4960aecc0b8f149e5677606cfe/LICENSE) | 開発限定・A | F-043・044／AT-52・53・58 | 部分構造の検索と書換え候補の抽出をCLIで比較。変更権限・適用先・反例の再実行は本体に残す | 同名の別処理やコメントが対象になる案は除く。Tree-sitter直結と重複させない |
| [Knip](https://github.com/webpro-nl/knip/blob/17f50d07b4472002b72d3413d94cdeed5c18c015/README.md)・[ISC](https://github.com/webpro-nl/knip/blob/17f50d07b4472002b72d3413d94cdeed5c18c015/LICENSE) | 開発限定・A | F-031・044／AT-40・53 | JS/TSの未使用候補を絞る。既存の依存解析にプラグイン経由の反例を追加 | 動的参照・削除不可の互換窓口を未使用としたら保留。結果から削除を実行しない |
| [Ruff](https://github.com/astral-sh/ruff/blob/c43b2afd786a3169a2dae50238f41932bfa81474/README.md)・[MIT](https://github.com/astral-sh/ruff/blob/c43b2afd786a3169a2dae50238f41932bfa81474/LICENSE) | 開発限定・A | F-043／AT-58 | Pythonの整形と診断候補を既存プロジェクトの設定で作成。変更前後と復旧の判断は本体に残す | 改行だけの例と式が変わる例を比較。既存ツールがあればそちらを優先。検査依頼での書込みは禁止 |
| [Biome](https://github.com/biomejs/biome/blob/fe187124fb362f8e52a74609199a9f3b736f55ec/README.md)・[MIT](https://github.com/biomejs/biome/blob/fe187124fb362f8e52a74609199a9f3b736f55ec/LICENSE-MIT) または [Apache-2.0](https://github.com/biomejs/biome/blob/fe187124fb362f8e52a74609199a9f3b736f55ec/LICENSE-APACHE) | 開発限定・A | F-043／AT-58 | JS/TSの整形候補と診断を分けて出す。既存設定の尊重と二度目の差分ゼロを照合 | 安全な修正という分類だけでは許可しない。既存フォーマッタと往復する場合は見送る |
| [StrykerJS](https://github.com/stryker-mutator/stryker-js/blob/2a0f4609e426b7c60a572653fa14561a5aea5f92/README.md)・[Apache-2.0](https://github.com/stryker-mutator/stryker-js/blob/2a0f4609e426b7c60a572653fa14561a5aea5f92/LICENSE) | 開発限定・A以後 | F-035・036／AT-44・45 | JS/TSの対象を壊した版が既存試験をすり抜けるか測る。隔離した判定関数に限定 | 旧版受理・条件反転を意図的に混ぜる。等価な変更や時間切れを検出成功としない。追加の経過時間も比較 |
| [mutmut](https://github.com/boxed/mutmut/blob/5ccfc8f397a195c4fec1b6b54683aebc79828966/README.rst)・[BSD-3-Clause](https://github.com/boxed/mutmut/blob/5ccfc8f397a195c4fec1b6b54683aebc79828966/LICENSE) | 開発限定・A以後 | F-035・036／AT-44・45 | Pythonで用意した親子終了の反例と機械的な変異を比較。既知の危険許可を取り逃すかを見る | 既存の264例を超える欠陥を拾えない範囲では増設しない。実行OSと分離条件を確認 |
| [diff-cover](https://github.com/Bachmann1234/diff_cover/blob/37eafc056a8bce9e1db614add9cc33ed80cc99fa/README.rst)・[Apache-2.0](https://github.com/Bachmann1234/diff_cover/blob/37eafc056a8bce9e1db614add9cc33ed80cc99fa/LICENSE) | 開発限定・A以後 | F-031・035／AT-44・55 | 既存のカバレッジと差分を重ね未通過行を返す。影響グラフにない変更を探す補助 | 通過しても誤判定を検知できない例を併用。計測の基準版が異なる場合は未確認 |
| [SQLGlot](https://github.com/tobymao/sqlglot/blob/d6aef3ee92b5dd4faf7e6f68ab02812c483a284b/README.md)・[MIT](https://github.com/tobymao/sqlglot/blob/d6aef3ee92b5dd4faf7e6f68ab02812c483a284b/LICENSE) | 条件付き・B以後 | F-044・033／AT-53・42 | 静的SQLからテーブル参照と式の差を抽出し、運用記録の実接続先と照合する案 | 同名別DB・動的SQL・方言違いで共有を断定する案は除く。実行中の値やSQLの外部送信は不要 |
