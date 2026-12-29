# UNHARNESS　設計テンプレートのためのOSS調査

2026年12月22日　[設計の入口](README.md) · [調査元と固定版](sources.json) · [製品への組込み方針](../../OSS.md) · [UTから回収する機能](component-selection.md)

**採るのは、変更したことだけを書き、実装で試し、別の記録から照合し、運用で見つかった反例を次に生かす仕組みです。** 変更を扱うすべての製品に同じ文書一式や外部サービスを要求すると、削りたかった検証が増えます。

## 選び方と調査範囲

49リポジトリに関係する50件の利用方法を調べました。①14件、②12件、③12件、④12件です。Pの設計例とPObserveは同じリポジトリの別用途です。公開手引き・仕様書を含みます。製品の組込み候補[56件](../../OSS-CANDIDATES.md)や[共通インフラ候補](../../INFRA-OSS.md)とは集計の単位が異なり、重複を含むので合算しません。

- 入口は「要件を分けたのに転記が増える」「検証回数が増えても見逃す」「運用上の不具合が次の変更に残らない」という三つの問題です。再送・権限・競合・移行・高速化を題材に、公式資料や具体例までたどれる方法を比較しました。
- 下の44件はGitHubの固定版を参照します。ほか6件は公式公開ページです。[出典台帳](sources.json)では公開ページと関連リポジトリの確認版を区別します。license_hint はGitHubがリポジトリ単位で返した参考値です。未判定・複数条件・ファイル固有の条件は、組込みを検討する際に原典を確認します。
- 文書とファイルを読んだ調査です。各製品の導入試験や処理速度の比較はしていません。コード・雛形・テスト本体を転用せず、依存も追加しません。新しい配布候補にする場合は[OSS-03〜05](../../OSS.md#2-研究と実装を分ける)から判断し直します。

## 比較して決めたこと

| 判断 | 選んだ方法 | 見直す条件 |
| --- | --- | --- |
| 新しい要求の増殖 | OpenSpecの差分単位に、Spec Kitの試せる条件を合わせる。既存目的で説明できればRは追加しない | 同じ目的の利用者が両立しない結果を必要とするなら目的と対象を再調査 |
| 上流を厚くする方法 | 18Fの問いとGOV.UKの実例を出発点に、採用案が覆る例を先に決める。方式を変えるときだけMADRの選択肢と代償を残す | 利用実績と条件が食い違えば調査記録に反証を追加。設計書の冊数を評価に使わない |
| テスト範囲 | 依存先を追うNxと、型や明示的な誤用を試すtrybuildを使い分ける。差分＋影響先＋必須試験を組み合わせる | 影響が不明なら全範囲。既知の欠陥を逃す条件では短縮を外す |
| 並行処理の品質 | Loomは実装内の順序、Porcupineは外から見た順序、PObserveは実行後の事象を扱う。AT-32で必要な層だけ選ぶ | 内部試験が通っても二重確保が見つかれば、端末側と管理側の観測を比較 |
| 高速化の判定 | FlameGraphで候補を探し、Criterion.rsの単体差とhyperfineのコマンド差を区別。最終判断は待機・転送・再判定を含むAT-22・39 | 単体が速くても全体時間・回帰・復旧が悪化するなら旧版へ戻す |
| 運用の重さ | OpenSLOの分母、Argo Rolloutsの判定保留、Temporalの再試行制限を採用。PC一台でも同じ記録形式を使う | 計測不能なら保留し、外部で実行済みか不明な仕事を再送しない |

## ① 企画・設計

| 出典 | 確認した仕組み | UNHARNESSで参考にする点 | 適用の限界・見送り |
| --- | --- | --- | --- |
| [18F UX Guide](https://github.com/18F/ux-guide/blob/e6698db059b46f84bc97e600935e334a945b2cc5/_pages/resources/research-plan.md#L12-L27) | 調査で答える問い、意思決定への影響、手法を先に置く | 調査開始時に「どの事実が出れば採否が変わるか」を決める | 保管済みの公開手引き。全案件に調査計画書を要求しない |
| [GOV.UK Design System Backlog](https://github.com/alphagov/govuk-design-system-backlog/blob/8725ffb20acaa707b6983f613eded52e84b346ce/docs/CONTRIBUTING.md#L19-L38) | 提案前に既存案を探し、利用者の必要性と実例を集める | 画面追加前に既存のCLIやエディタで困る場面を確認する | 公開手引き。提案ごとに試作品や委員会の審査を課さない |
| [Taguette](https://www.taguette.org/) | 資料の該当箇所にタグを付けて抽出する | 発見IDに出典の位置と観測条件を結び、反証も同じ問いから引けるようにする | 原文や個人情報を変更定義へ複製しない。タグ数で支持率を決めない |
| [Evidence](https://github.com/evidence-dev/evidence/blob/ce622f3466ba9ea436f5e3686f89e7c062998e3c/README.md#L19-L23) | SQLによる集計とMarkdownの説明を一緒に管理する | 数値を根拠に採否を決める場合は集計方法、入力版、除外条件を参照する | 報告サイトは組み込まない。単一環境の速度差を全体の短縮率に広げない |
| [GitHub Spec Kit](https://github.com/github/spec-kit/blob/b99507125d854013ce545171d85d563da5be76cc/templates/spec-template.md#L26-L116) | 優先度の根拠、個別に試せる利用場面、境界事例、成功条件を記す | 要求は目的と成功条件に絞り、反例は要件ごとに定義する | 要求・要件・試験に同じ説明を転記しない |
| [OpenSpec](https://github.com/Fission-AI/OpenSpec/blob/4f28a56a994ddbcdd647c1639036ab8c8b6d62a6/docs/concepts.md#L352-L403) | 現行仕様と変更案を分け、追加・変更・削除を要件単位で統合する | 対象版と変える要件IDを固定し、既存の受入条件への影響を追う | 変更案の登録だけで現行仕様を更新しない |
| [AWS AI-DLC](https://github.com/awslabs/aidlc-workflows/blob/71ddf59171497d2d7fd953f65fb9e042b9f5661d/docs/guide/05-1-interactive-composer.md#L17-L22) | 作業内容とコードから必要な工程の最小案を提案する | AT-22で小修正と権限変更を分け、追加する設計と理由を示す | 工程数を一律に固定しない。必須確認は省略候補から外す |
| [arc42](https://arc42.org/overview/) | 外部境界、実行時の振る舞い、品質シナリオ、リスクを分ける | 境界が動く場合に限り責任の移動先と故障時に保つ条件を明記する | 全章を変更ごとに作らない |
| [MADR](https://github.com/adr/madr/blob/0aeec91ad7d208ecc1e8244b4d8b73ee11aeb26d/template/adr-template.md#L19-L53) | 判断軸、候補、採否の理由、代償、決定の確認方法を残す | 戻しにくい判断に限り、代替案と決定を覆す観測条件を残す | 局所修正ごとに別の決定文書を増やさない |
| [Structurizr](https://docs.structurizr.com/dsl/language) | 構成要素と関係を定義し、目的別に表示する | 変更IDと部品の関係を一度定義し、四つの領域で必要な項目だけを表示する | 独立した実測値を設計上の期待から生成しない |
| [StrictDoc](https://strictdoc.readthedocs.io/en/stable/stable/docs/strictdoc_01_user_guide.sdoc.html) | 要件を識別子で結び、ソースとの対応もたどる | 既存のF・NF・ATと実装箇所をIDで引き、対応表を生成する | ソース追跡は同ガイドで実験的機能。対応の存在だけで合格にしない |
| [AsyncAPI](https://github.com/asyncapi/spec/blob/f98baaf014502fbcb73e75a28800f01d145c5758/spec/asyncapi.md#L2648-L2679) | 関連するメッセージを照合するIDの取得位置を定義する | AT-09で受付と応答の依頼IDをどこから読むか決め、再送キーと区別する | ID一致だけで重複実行の防止や保存内容の不変を保証しない |
| [P](https://p-org.github.io/P/tutorial/twophasecommit/) | 二相コミットの例で、安全性と障害条件付きの進行性を区別する | AT-32の競合では二重確保の禁止と、待機を解く前提を分ける | 全機能の形式モデルを要求しない。モデルの結果を実機の受入に数えない |
| [CUE](https://cuelang.org/docs/concept/how-cue-enables-data-validation/) | 必須・任意の項目や型などの制約をデータと照合する | 設計CIで欠落と両立しない設定を検出し、該当箇所を返す | 専用言語の追加は保留。構造検査で調査の妥当性まで判定しない |

## ② 実装・テスト

| 出典 | 確認した仕組み | UNHARNESSで参考にする点 | 適用の限界・見送り |
| --- | --- | --- | --- |
| [Nx](https://github.com/nrwl/nx/blob/c357c3821cb31d47db12237abb088149690a7327/astro-docs/src/content/docs/features/CI%20Features/affected.mdoc) | Git差分からタスクの入力と出力の利用先を追跡 | AT-22で変更の影響先と必須試験を合算。判別できない範囲は通常試験に戻す | リポジトリ全体のNx移行やパスだけでの省略 |
| [cargo-nextest](https://github.com/nextest-rs/nextest/blob/1e2e0f7c3daecc9c4262d510d3213f5547042330/site/src/docs/ci-features/archiving.md) | 指定したRust部品に依存する側の試験バイナリを抽出 | AT-34で試験対象と実行先を分け、対象版と選定理由を残す | 試験を絞ってもビルドが短縮するとは限らない |
| [dependency-cruiser](https://github.com/sverweij/dependency-cruiser/blob/7ba2a9362553a15c2c9ae4ded24b05229adbbf36/doc/cli.md) | TypeScriptの循環参照や本番コードから試験用コードへの依存を検出 | UT分解時に中核から画面・端末固有処理への新規依存を検出 | 既存の全違反を一括解消するまで移植を止める運用 |
| [cargo-modules](https://github.com/regexident/cargo-modules/blob/8c0252fb5a2eb7e6908ad92743a71a2673c38e87/README.md) | Rust部品内のモジュール依存を可視化し循環を検出 | AT-39の差替えで照合処理が外側の実行制御を参照しないか調べる | 循環がなくても一方向の境界違反は起こる |
| [cargo-semver-checks](https://github.com/obi1kenobi/cargo-semver-checks/blob/b343916fbf914a0029b1d0978ec043d0b38d62c0/README.md) | 基準版と比較してRust公開APIの互換性違反を検出 | AT-17・39で外部公開するRust部品がある場合の互換性確認 | 型や機能構成による見落としがあり実行時の同等性は別途確認 |
| [trybuild](https://github.com/dtolnay/trybuild/blob/c224867ff60ef8006f00749d938fffc6e95a437f/README.md) | 不正な使い方をコンパイルさせて失敗理由を照合 | AT-12で検査専用の型から配備を呼べないことを試す | 診断文の全面固定や実行時の権限検査の省略 |
| [JSON Schema Test Suite](https://github.com/json-schema-org/JSON-Schema-Test-Suite/blob/5010d028b8ad1ae1cce4ee85e495730cd38f374a/validation/validation-test-schema.json) | 同じスキーマに入力例を束ね、方言ごとに妥当性を確認 | AT-07でCLIとMCPが共通形式に変換した後の入力を同じ例で確認 | 形式の妥当性だけで受付の副作用までは判定しない |
| [MCP Conformance](https://github.com/modelcontextprotocol/conformance/blob/42652fa94e5797dab97380c765564ecb2d4ccbbe/SDK_INTEGRATION.md) | クライアントとサーバーに分けて通信手順を試験 | AT-15でMCP単独の初期接続、ツール呼出し、再照会を分ける | プロトコル適合だけで案件分離や再送の正しさは決めない |
| [Schemathesis](https://github.com/schemathesis/schemathesis/blob/f4fa60971962d6e25fb2e7d90812718e2cd1e582/docs/explanations/data-generation.md) | API仕様の制約から境界値と不正入力を生成 | API境界で上限の直前・直上や必須項目欠落を試す。拒否時の無作用は個別に定義 | CLIやMCPへの直接適用や実サービスへの無制限送信 |
| [Proptest](https://github.com/proptest-rs/proptest/blob/70cf37d46b7d83393b6ed94c611f8c52209f585d/book/src/proptest/getting-started.md) | 失敗を保ったまま入力を縮小し回帰用に保存 | AT-09で再送時に上書きを起こす最短の操作列を探し、再現例を残す | 乱数の試行件数による合否判定 |
| [Loom](https://github.com/tokio-rs/loom/blob/d450c264e138d1661721dd194d2dea1bca0e46cb/README.md) | Rustの並行処理でスレッドの実行順を変えて試験 | AT-32・33で同一プロセス内の予約競合と停止・完了の順序を調べる | 複数端末の通信断や再起動はこの試験だけでは扱えない |
| [cargo-hack](https://github.com/taiki-e/cargo-hack/blob/62c62852210d8d9544b1d0f9b0207d18a5bef55e/README.md) | Rustの機能フラグ単体や組合せを選んで試験 | AT-15・17でMCP単独版と正式配布版の構成差を確認 | 変更ごとに未提供構成を含む全組合せを実行する運用 |

## ③ 検証・計測

| 出典 | 確認した仕組み | UNHARNESSで参考にする点 | 適用の限界・見送り |
| --- | --- | --- | --- |
| [PObserve](https://github.com/p-org/P/blob/05038c898acb9a0e25e6c6d878df3111e883991e/Docs/docs/advanced/pobserve/pobserve.md#L19-L29) | サービスが残したログの事象列を仕様と突き合わせる | AT-09・10の再送で受付、起動、確定を別々に読む | ログが欠けた区間を成功とはみなさない。専用言語の導入は保留 |
| [Porcupine](https://github.com/anishathalye/porcupine/blob/97cd067defd99df172053ba7f4ca5bbae57fe446/README.md#L3-L14) | 逐次仕様と並行実行の履歴から、成立する順序の有無を調べる | AT-32の最後の一枠で、開始と返答、確保時点を残す | 時計順だけで正誤を決めない。探索の打切りは未判定 |
| [Elle](https://github.com/jepsen-io/elle/blob/987728777c076ad68a1dab29729b24e13aae7c01/README.markdown#L6-L22) | 外から観測した取引履歴の依存と循環を調べる | AT-32・37で資源確保と精算の読み書きを追い、矛盾した最小区間を調べる | 観測できない外部取引の整合を推定しない |
| [Toxiproxy](https://github.com/Shopify/toxiproxy/blob/b8b62b6238c22ec86e944a25bdeb4bda05534011/README.md#L416-L433) | 通信を遮断し、一定時間後に接続を閉じる条件を指定する | AT-09・10で応答を落とす時点を保存前、保存後、起動後に変える | 通信断だけでは保存完了時点は分からない。合成環境だけで実施 |
| [go-cmp](https://github.com/google/go-cmp/blob/d48f6b5daa4acf1fa41cd641c703d4986c5870f8/README.md#L7-L25) | 比較対象ごとに等価性の決め方を変えられる | AT-34・39で無視してよい表示差を先に限定し、入力版・結果・副作用は別々に照合 | 失敗後に比較除外を増やさない。Goへの依存は追加しない |
| [cargo-mutants](https://github.com/sourcefrog/cargo-mutants/blob/a7a932249b050727a9b38b39ec747474d2e28371/README.md#L7-L25) | 挙動を変える欠陥を入れ、試験で発見できるかを調べる | AT-22で確かに失敗する欠陥例と正常例を固定し、短縮前後の見逃しと誤指摘を比較 | 毎回の全変異実行は見送り。挙動の変わらない例は分母から分ける |
| [Criterion.rs](https://github.com/criterion-rs/criterion.rs/blob/4c59c174bb2b861a636e29a857bfbd46607d572a/README.md#L32-L46) | Rustの小さな処理を反復して過去の測定と比較する | AT-39でバッファ再利用、読み込み、照合を分けて測定 | 単体の改善をCI全体の短縮に換算しない |
| [hyperfine](https://github.com/sharkdp/hyperfine/blob/c5161524980522320c7d3425e714cc0965a869a5/README.md#L12-L26) | コマンドの反復、事前実行、結果の書き出しを分ける | AT-39で起動直後と再実行の分布を分け、準備を含む時間も併記 | 事前実行で隠れる初回の遅延を捨てない |
| [HdrHistogram](https://github.com/HdrHistogram/HdrHistogram/blob/de84b0a7de2378abfc405da503bf4898e84ea98e/README.md#L58-L84) | 広い値域の頻度分布から分位点を読む | AT-31・34で待機、転送、実行と全体を別計測。件数と遅い試行を残す | 区間のp90を足さない。少数試行の分位点を保証に使わない |
| [k6](https://github.com/grafana/k6/blob/682f848f08611f92201f299111287dcc3b909ce8/README.md#L49-L76) | 負荷の形と計測値の閾値を別に記す | AT-31・32で依頼到着条件と同時数を固定し、成功率と待ち時間を比較 | 飽和時の未処理を母数から除外しない。常時負荷試験は課さない |
| [FlameGraph](https://github.com/brendangregg/FlameGraph/blob/41fee1f99f9276008b7cd112fca19dc3ea84ac32/README.md#L1-L24) | 実行中のスタック標本を集計して可視化する | AT-39の前に実行時間を費やす経路を探し、Rust化の対象を絞る | CPU標本だけでは転送待ちや承認待ちを説明できない |
| [wrk2](https://github.com/giltene/wrk2/blob/44a94c17d8e6a0bac8559b53da76848e430cb7a7/README.md#L319-L345) | 一定の投入率で予定送信時点と実際の遅れを区別する | AT-31で遅い端末に依頼が届かない間の待ちも測り、固定割当と比較 | HTTP負荷生成器は導入しない。対話処理と定期処理を混ぜない |

## ④ 運用・保守

| 出典 | 確認した仕組み | UNHARNESSで参考にする点 | 適用の限界・見送り |
| --- | --- | --- | --- |
| [OpenTelemetry](https://github.com/open-telemetry/opentelemetry-specification/blob/0600e6cfbf0b01174c853d478395bc1a099547fa/specification/logs/data-model.md#L165-L178) | ログに発生時刻・観測時刻とトレース・処理単位のIDを持てる | 依頼・試行・操作IDを突合し、端末の再接続で遅れた記録を区別 | 記録時刻の差だけで処理時間を決めない。会話や鍵は送らない |
| [OpenSLO](https://github.com/OpenSLO/OpenSLO/blob/e0259752f252276485cfa2708dac2db00c2f3464/website/docs/specification.md#L175-L246) | 指標、目標、計測期間を組み合わせる | 構成別に分母・目標・対象期間を定め、目標未設定と欠測を分ける | 二重計上や越権は1件で対象を止め、許容率に含めない |
| [Sloth](https://github.com/slok/sloth/blob/dfab41f326c042e75f9cf7262ef66d19a755cb54/README.md#L24-L35) | 一つの目標から複数の時間幅で許容失敗量の消費を監視する規則を生成 | 目標設定後に待機時間の超過が突発か継続かを見分ける | 既定の時間幅や通知閾値を流用しない |
| [Alertmanager](https://github.com/prometheus/alertmanager/blob/448acfea2e7a9ac15e4b2d678a7e5e6e552e1700/docs/alertmanager.md#L8-L60) | 通知を集約し、関連アラートがある間は従属する通知を抑える | 同じ管理機の停止に伴う複数PCの警報を束ね、個別の履歴を残す | 契約をまたいで集約しない。個別の越権通知を抑えない |
| [Argo Rollouts](https://github.com/argoproj/argo-rollouts/blob/0c1c2cd923e07bb3b64cd8f3c0d61d8a66198d32/docs/features/analysis.md#L1185-L1192) | 配備時の分析で成功・失敗のどちらにも該当しなければ一時停止 | 配備後の判定に保留を設ける。失敗なら互換性を確認して直前の正常版へ戻す | Kubernetesは必須にしない。データの復旧は別に判断 |
| [Kubernetes Scheduler](https://github.com/kubernetes/website/blob/2ae1bcca04e1993ffb3f3ec6ca77a1b3e48325dd/content/en/docs/concepts/scheduling-eviction/kube-scheduler.md#L60-L75) | 実行可能な候補を絞り、残った候補を順位付け | 権限・接続・必要資源で候補を絞り、待機と転送を含む見込み時間で選ぶ | 空き容量だけで割り振らない。計測の古い端末は除外 |
| [Temporal](https://github.com/temporalio/documentation/blob/dddd1f24f3deb3bfb27c9a68f6d930370df96a59/docs/encyclopedia/retry-policies.mdx#L170-L222) | 再試行の間隔、上限回数、再試行しないエラーを設定 | 外部受付を照合し、未実行と確定した一時障害だけを回数上限付きで再試行 | 応答消失時に同じ依頼を無条件に再実行しない |
| [OpenTofu](https://github.com/opentofu/opentofu/blob/923192f45336aaa1b658f558466fbe8ef192ffcf/website/docs/cli/commands/state/index.mdx#L22-L40) | 手元と遠隔で同じ状態操作を使い、変更前の控えを残す | PCからVMへの移行で操作と照合条件を共通化し、保管先を切り替える | 通信遅延・権限・控えの保護は環境別に確認 |
| [Litestream](https://github.com/benbjohnson/litestream/blob/c105ef5fd055b851e29e2467b1602a51fdf726b3/replica.go#L833-L847) | 複製から時点と出力先を指定してSQLiteを復元 | 管理機の台帳を隔離先へ戻し、確定済みの受付IDを外部記録と突合 | 復元成功だけで切替を許可しない。失効済み権限を戻さない |
| [restic](https://github.com/restic/restic/blob/20a603e98f42a64b56015d9ca8d88ce78440edc8/doc/050_restore.rst#L23-L43) | ホスト・パスでスナップショットを選び別のディレクトリへ復元 | 成果物・証拠・配布記録を版ごとに隔離復元し、内容の照合値を確認 | 最新の控えを常に正常とみなさない。稼働先を上書きしない |
| [Netflix Dispatch](https://github.com/Netflix/dispatch/blob/dd2837e82a0bf5565b1b4b4b91ea30b7262d4061/README.md#L1-L32) | 障害時の作業追跡と復旧後の振り返りを支援 | 障害IDから影響・復旧確認・再発対策をたどり、未解決の原因を①の調査に戻す | アーカイブ済み。他サービスとの連携や実装は採用しない |
| [Renovate](https://github.com/renovatebot/renovate/blob/4719bc056a7c98719227b82fbcd17d4ac747a4e6/docs/usage/configuration-options.md#L3100-L3109) | 更新版の公開日時が不明な場合の安定判定を設定できる | 依存更新の候補に公開日時と判定根拠を残し、不明なら保留 | 経過時間を互換性や安全性の証明にしない |

## 最初の検証順

1. AT-01〜03で基準版と候補を分離する。自己承認を検出できるかが先です。
2. AT-22で通常と短縮案を比較し、AT-09・32で保存後の上書きと二重確保を見分けます。模擬試験の結果と実機結果を分けます。
3. AT-31・34・39では固定割当と現行実装を残します。機種差・転送・同時負荷を含めた差が分かるまで自動選択・クラウド・Rustを既定にしません。
4. AT-35〜38で復旧時の重複・未許可の送信・消去漏れを確認します。障害の種類を特定してから既存要件を改訂します。
