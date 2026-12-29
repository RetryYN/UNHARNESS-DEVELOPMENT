# UNHARNESSの実行管理と運用に使うOSS候補

2026年12月22日　[ハーネスの配備案](INFRA.md) · [OSSの採用要件](OSS.md) · [既存56件](OSS-CANDIDATES.md)

**1台での開発には既存のPackとOS標準の機能を使い、Linux機とVMの共通配備からDocker Engine＋Composeを試します。** 実行管理・分散処理は次の6件を比較しました。既存の運用候補12件と合わせた18件は調査対象です。新たなソース移植や同梱を決定したものはありません。

## ハーネスの実行管理に関する6件

リンクは調査対象の固定版とルートのライセンスです。利用前には個別ファイル、配布バイナリ、依存、接続するサービスの条件を確認します。

| 候補 | 判断 | UNHARNESSで確かめること |
| --- | --- | --- |
| [HyperQueue](https://github.com/It4innovations/hyperqueue/tree/ddea195148474dd34ed1297a3fd5f860e8dad8f9) · [MIT](https://github.com/It4innovations/hyperqueue/blob/ddea195148474dd34ed1297a3fd5f860e8dad8f9/LICENSE) | **最初に設計を参照。** Rust製の分散処理。[資源の割当](https://it4innovations.github.io/hyperqueue/stable/jobs/resources/)・[実行ごとの番号](https://it4innovations.github.io/hyperqueue/latest/jobs/failure/)が参考になる | 登録時のCPU数と現在の空きは別に扱う。障害時に最初からやり直す動作は対話や配備へ適用しない。元の実行が不明な間は保留し、旧世代の結果を拒否する |
| [OpenHands Software Agent SDK](https://github.com/OpenHands/software-agent-sdk/tree/3c9210e89d1037d7371681409e040a0b59a7f252) · [MIT](https://github.com/OpenHands/software-agent-sdk/blob/3c9210e89d1037d7371681409e040a0b59a7f252/LICENSE) | **設計参照。** [ローカル・遠隔の共通操作](https://docs.openhands.dev/sdk/arch/conversation)と[会話の復元](https://docs.openhands.dev/sdk/guides/convo-persistence) | 端末を替えても実行IDで照会し、許可した差分イベントだけを返す。会話や鍵を中央に複製せず、T3と別の起動経路を増やさない |
| [Dev Container CLI](https://github.com/devcontainers/cli/tree/2e62051db877ec9fb151f836e25fa685c0283c29) · [MIT](https://github.com/devcontainers/cli/blob/2e62051db877ec9fb151f836e25fa685c0283c29/LICENSE.txt) | **環境差が残った場合の外部比較。** [開発環境の起動・実行](https://github.com/devcontainers/cli)を検査用イメージの直接実行と比べる | 同じ2リポジトリの検査を手元・VMで比較。ホスト共有、追加機能、起動時の処理、暗黙の再ビルドを確認し、未審査の設定をそのまま実行しない |
| [NATS Server / JetStream](https://github.com/nats-io/nats-server/tree/99d56b4888e14d33fa42bae3cf9cc3e81607291f) · [Apache-2.0](https://github.com/nats-io/nats-server/blob/99d56b4888e14d33fa42bae3cf9cc3e81607291f/LICENSE) | **実行待ちの配信が詰まったときの候補。** [空いた実行機が取りに行く方式](https://docs.nats.io/learn/jetstream/pull-consumers) | 最初は台帳と未送信の指示で運用する。接続数、配信待ちp90、再送量を測り、導入後の差を比較。受信確認が失われても、処理の取得と結果確定は台帳で一度に限る |
| [Temporal Server](https://github.com/temporalio/temporal/tree/bfe4c2477330620d88e02345543117d6bd0757bf) · [MIT](https://github.com/temporalio/temporal/blob/bfe4c2477330620d88e02345543117d6bd0757bf/LICENSE) | **長い工程の再開が複雑になった場合の比較。** [作業の種類別に待ち行列を分ける](https://docs.temporal.io/task-queue) | 既存OS-28の調査対象はサンプル。ここではサーバー運用・復旧も含めて比べる。NATSと同時に導入せず、二つの仕組みが同じ依頼を再実行しないようにする |
| [Headscale](https://github.com/juanfont/headscale/tree/7ebe573694864f888a2f3e45eaecec30411f3513) · [BSD-3-Clause](https://github.com/juanfont/headscale/blob/7ebe573694864f888a2f3e45eaecec30411f3513/LICENSE) | **自宅の検証網に限った代替案。** [Tailscaleの制御サーバーを自己運用](https://github.com/juanfont/headscale) | スマホと登録PCの疎通を比較する場合に限る。クライアントは別審査。端末が通信できても案件の実行権は付けない。顧客の導入必須条件にしない |

[既存56件](OSS-CANDIDATES.md)のOS-19・20はT3 CodeとOrca、OS-26〜29は接続再開・資源・実行担当・子プロセス、OS-46〜48はMCP・認可・利用量です。たとえばGitHub Actions RunnerはOS-29に含まれます。[ラベルと稼働状況による割当](https://docs.github.com/en/actions/reference/runners/self-hosted-runners)をCI連携で利用し、端末の動的な空きや契約ごとの制限はUNHARNESSが判断します。

## 配備・監視・復旧の12件

候補名は調査したコミットの対象箇所、ライセンス名は同じ版のルートの原文にリンクします。各版は調査の基準です。実際の配備時には配布版・バイナリ・追加部品・利用条件を再確認します。

| 候補・一次資料 | いつ使うか | 役割 | 採用前に確かめること |
| --- | --- | --- | --- |
| [Moby（Docker Engineの基盤）](https://github.com/moby/moby/blob/18a6432a075d01966729f532acbc4094708224fd/README.md#L23-L29) · [Apache-2.0](https://github.com/moby/moby/blob/18a6432a075d01966729f532acbc4094708224fd/LICENSE) | 先行・運用 | Linuxの隔離機とVMで同一イメージを起動。Docker Desktopの再配布は対象外。 | [Linux Engine](https://docs.docker.com/engine/)で非特権の変更検査を実行。再起動後に一時領域を失っても復元できるか測る。 |
| [Docker Compose](https://github.com/docker/compose/blob/051fa5e1c71ba3e3e97d99b890c2620ef40b4f0c/README.md#L19-L25) · [Apache-2.0](https://github.com/docker/compose/blob/051fa5e1c71ba3e3e97d99b890c2620ef40b4f0c/LICENSE) | 先行・運用 | 手元と1台のVMでサービス定義を共有。環境差分を限定する。 | [設定の展開とdigest固定](https://docs.docker.com/reference/cli/docker/compose/config/)後、再ビルド・ホストパス・本番DBの混入を検出する。 |
| [Skopeo](https://github.com/podman-container-tools/skopeo/blob/727df33817d036964833eb60a9b5ee37b3c6bdcd/docs/skopeo-copy.1.md#L60-L66) · [Apache-2.0](https://github.com/podman-container-tools/skopeo/blob/727df33817d036964833eb60a9b5ee37b3c6bdcd/LICENSE) | レジストリ間の転送時 | 検査済みイメージを別の非公開レジストリへコピーする。 | 許可済みの接続先で `--preserve-digests` を試す。転送元と転送先のmanifestを照合し、不一致・署名欠落時は配備しない。 |
| [Syft](https://github.com/anchore/syft/blob/ce24ad3ac1e0b91f355d244b00e66d25d6b2c866/README.md#L7-L13) · [Apache-2.0](https://github.com/anchore/syft/blob/ce24ad3ac1e0b91f355d244b00e66d25d6b2c866/LICENSE) | CIで比較 | 配るイメージやディレクトリから部品表を作る。既存CIで十分なら追加しない。 | 既知の間接依存とOSパッケージを加え、部品表と実物の差分を検出。表示義務は部品表だけで決めない。 |
| [Cosign](https://github.com/sigstore/cosign/blob/f3f035b91096657a55e06b250a0c60218b92c76d/README.md#L7-L13) · [Apache-2.0](https://github.com/sigstore/cosign/blob/f3f035b91096657a55e06b250a0c60218b92c76d/LICENSE) | CIで比較 | OCIとファイルの署名・検証。標準の証明機能で不足する場合に比較。 | [発行者と署名者](https://docs.sigstore.dev/cosign/verifying/verify/)を固定し、別の作成者や別版を拒否する。非公開情報の外部記録範囲も確認する。 |
| [restic](https://github.com/restic/restic/blob/20a603e98f42a64b56015d9ca8d88ce78440edc8/README.md#L7-L13) · [BSD-2-Clause](https://github.com/restic/restic/blob/20a603e98f42a64b56015d9ca8d88ce78440edc8/LICENSE) | 復旧演習で比較 | 整合済みのDB書出しと素材の暗号化バックアップ。稼働DBの整合処理は製品側で行う。 | [全データ検査](https://restic.readthedocs.io/en/stable/045_working_with_repos.html)と空環境への復元を別々に試す。鍵の復旧、破損検出、読出し原価を記録する。 |
| [OpenTofu](https://github.com/opentofu/opentofu/blob/923192f45336aaa1b658f558466fbe8ef192ffcf/README.md#L8-L14) · [MPL-2.0](https://github.com/opentofu/opentofu/blob/923192f45336aaa1b658f558466fbe8ef192ffcf/LICENSE) | 環境の再作成が増えたら | VM・DNS・保管領域の差分管理。共通の入力から配備先ごとの定義を生成する候補。 | 変更計画で他サイトや本番の削除を検知。環境別に[状態の保護](https://opentofu.org/docs/language/state/sensitive-data/)・排他・復元を検証し、プロバイダーも別審査する。 |
| [OpenTelemetry Collector](https://github.com/open-telemetry/opentelemetry-collector/blob/a0b7f4f5859d1744a987c216d51757ce743ee57b/README.md#L50-L56) · [Apache-2.0](https://github.com/open-telemetry/opentelemetry-collector/blob/a0b7f4f5859d1744a987c216d51757ce743ee57b/LICENSE) | 観測の接続先が増えたら | 許可した集計値の転送に限定。OS-36の送信項目の選別は自社で行う。 | [収集・転送](https://opentelemetry.io/docs/collector/)の停止時も業務保存は継続。模擬の本文・鍵が出力に現れないことを確認する。 |
| [Podman](https://github.com/podman-container-tools/podman/blob/66b0e407b2b56607ba592dd7c779415383849e57/README.md#L3-L9) · [Apache-2.0](https://github.com/podman-container-tools/podman/blob/66b0e407b2b56607ba592dd7c779415383849e57/LICENSE) | 代替実行環境 | rootless実行を優先する環境でDocker Engineと比較する。 | [外部のCompose実装](https://docs.podman.io/en/latest/markdown/podman-compose.1.html)も固定し、権限、ボリューム、終了シグナル、再起動を比べる。 |
| [Coolify](https://github.com/coollabsio/coolify/blob/a4b47a917ecbcfab0e0a620e594e9bbc85a606c6/README.md#L10-L16) · [Apache-2.0](https://github.com/coollabsio/coolify/blob/a4b47a917ecbcfab0e0a620e594e9bbc85a606c6/LICENSE) | 画面運用が必要な場合 | 複数VMの配備画面候補。既存CIと配備権限を重ねない。 | [管理画面](https://coolify.io/docs/)の停止中も旧版に戻せること、配備主体が一つであること、保守時間を確認する。 |
| [K3s](https://github.com/k3s-io/k3s/blob/cff990fc3923da9a14865192c5eaa7e846f03af2/README.md#L1-L7) · [Apache-2.0](https://github.com/k3s-io/k3s/blob/cff990fc3923da9a14865192c5eaa7e846f03af2/LICENSE) | 複数ノードの運用が必要な場合 | 常時稼働サービスの配置・復旧を複数台で行う候補。端末への開発依頼はUNHARNESSが担当。 | [必要資源](https://docs.k3s.io/installation/requirements)を含む常駐費と障害復旧時間を単一VMと比較。初回検証では構築しない。 |
| [workerd](https://github.com/cloudflare/workerd/blob/12d79f4236ce9115700f348e7fb9dbd31246c6fc/README.md#L3-L9) · [Apache-2.0](https://github.com/cloudflare/workerd/blob/12d79f4236ce9115700f348e7fb9dbd31246c6fc/LICENSE) | Workerの互換性調査 | 自己運用のWorkers実行環境をNode移植と比較する。 | 同じリクエストでWorker入口、D1、素材、共同編集、Cronの実動作を個別に確認。ランタイムが起動しただけでは互換としない。 |

## 製品の配布範囲

- この18件は既存の56件と分けた調査です。運営者が用意する外部ツール、CIだけの検査、将来の比較を区別します。Pack、デスクトップ版、MCPの配布物に各ツールの実行ファイル、ソース、画面、設定例は同梱しません。実行時に存在を前提とする場合は導入条件に明示します。
- OSS本体のライセンスと、商用配布物や外部サービスの契約は別々に確認します。Mobyの調査結果を[Docker Desktopの利用条件](https://docs.docker.com/subscription/desktop-license/)に流用しません。コンテナに含まれるOS、Node、辞書、ライブラリ、フォント、ブラウザへ届くコードも配布物ごとに照合します。
- 開発用のツールを製品に含めたり、顧客へイメージを渡したりする場合は、対象バージョン・変更・依存・配布先を記録し直します。必要なライセンス、帰属、変更表示、ソース提供等を[OSS-07〜11](OSS.md#4-配布する内容から表示を決める)で確認します。第三者向けの表示は実際の採用範囲を基準にします。
- この比較は実行管理と運用に使う候補を対象とします。利用先の依存関係とサービス契約は別途調べます。
