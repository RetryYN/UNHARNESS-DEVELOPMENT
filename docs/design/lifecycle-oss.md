# 製品の独立・配布・サービス終了で見落としやすい条件

2026年12月24日　[採用要件](../../OSS.md) · [候補56件と追加21件](../../OSS-CANDIDATES.md) · [実行管理・運用18件](../../INFRA-OSS.md) · [要件と試験](index.md)

**先に直すのは、どの版がどこで使われ、誰が引き取ったかを照合する部分です。** リポジトリ移設、利用先への配備、利用権の開始、実際の利用、支払、廃止には、それぞれ別の証拠が要ります。既存の実行記録と製品ごとの正本を使い、変更の影響先や未確認の宛先を再構成できるか試します。

以下の12件は資料比較のみです。左列の名称は公式資料、ライセンス名は調査時点のソースの固定版へリンクします。右列はUNHARNESSで試す案です。候補の動作を保証するものではありません。製品依存、常駐サービス、必須CI、部分移植候補の追加はありません。導入を検討するときは、実際に使う版・依存・配布先で[OSS-01〜02](../../OSS.md#1-採用を決める)を照合します。

**今回の隔離試験**　[製品の配備](../../experiments/lifecycle/README.md)で配備IDを変えると同じ失敗版が戻る条件を再現し、製品・環境・成果物を突合する案を試しました。[サービス提供](../../experiments/service_delivery/README.md)ではLagoの計量方式から、再送で時刻が変わる例を取り入れました。取引IDと到着時刻の組で数えると2件、元の発生時刻を保つと1件です。これらは合成入力を使った自社の比較で、各OSSへの接続・導入は行っていません。

## 製品の独立と配備

| 比較先と確認版 | 見落としやすい点 | 既存の候補との分担・試験案 |
| --- | --- | --- |
| [Backstage](https://backstage.io/docs/features/software-catalog/descriptor-format/) · [Apache-2.0](https://github.com/backstage/backstage/blob/c0844327254fe8386e500a28a1ebd3f93fabbee9/LICENSE) | 部品の責任者、所属システム、提供・利用API、依存関係を別に記述できます。責任者欄から操作権を発行できるとは限りません。 | **F-004・005・046／AT-04・05・66**　Android Repoの参加宣言とOpenFGAの操作権の間で、製品・リポジトリID・相対ルート・保守先を対応付けます。共用リポの一部を移設しても、別製品の書込権が広がらず、引受先が判別できるか試します。 |
| [Changesets](https://changesets.dev/guide/fixed-packages) · [MIT](https://github.com/changesets/changesets/blob/808bb6e477f7c5f0da7022d42d6b1a404d6f998a/LICENSE) | 一緒に版を上げて公開する組と、[改訂対象だけを公開する組](https://changesets.dev/guide/linked-packages)で、配布先は変わります。 | **F-006・020／AT-06・25**　Pact Brokerは互換性の比較先です。提供側の同じ仕様パスを利用先Aは新版、Bは旧版で使う場合を追加し、更新の単位と互換性を分けます。複数リポの合流順や本番の稼働証拠は別に照合します。 |
| [ORAS](https://oras.land/docs/1.4/commands/oras_cp/) · [Apache-2.0](https://github.com/oras-project/oras/blob/92e49880c2ecdfd89f354ca6783c2ba1414da821/LICENSE) | OCIの成果物と、それを参照する付属物の再帰コピーは区別されます。1.4の再帰指定はプレビューです。 | **F-013・014／AT-17・18**　Skopeoの転送、Syftの部品表、Cosignの署名を使う場合、移管先で成果物だけ一致し、部品表や署名が欠ける例を試します。OCIを使う経路に限定した比較候補です。 |
| [Dependency-Track](https://docs.dependencytrack.org/usage/impact-analysis/) · [Apache-2.0](https://github.com/DependencyTrack/dependency-track/blob/f1f870cf74524b276a677c8300a9b7dbf4a11e4b/LICENSE.txt) | 部品と版から利用製品を逆引きできます。最新版限定や休止製品の除外を選ぶと、回収対象が隠れ得ます。 | **F-014・020・031／AT-18・55・67**　Nxの変更影響と配布済み部品の逆引きを分けます。旧版を含む配布物、休止端末、復旧用の控えを照合し、未照会を回収済みに数えません。部品表から実際の導入先は確定できません。 |
| [Eclipse hawkBit](https://hawkbit.eclipse.dev/) · [EPL-2.0](https://github.com/eclipse-hawkbit/hawkbit/blob/26c3167cf88abbd7aa7fa20725af8d5f210d602e/LICENSE) | 端末群の段階配備、割当後の配布内容固定、移行を要する更新を扱います。後から接続する端末にも割当が発生します。 | **F-002・020／AT-02・25・67**　Argo Rolloutsの段階配備とelectron-updaterの更新先選択に、休止端末の復帰を加えます。同一失敗版を別の配備IDで再送し、失敗条件が残る間は再適用せず、修正版は通るか試します。 |
| [Sqitch](https://sqitch.org/docs/manual/sqitch-verify/) · [MIT](https://github.com/sqitchers/sqitch/blob/b08e5c8a773ee4ab5ea4ab7cf6f7a16c55d6994e/LICENSE.md) | 検査スクリプトがない変更では、検証コマンドが警告を出しても失敗になりません。 | **F-010・020／AT-13・25**　既存の必須試験一覧に、該当するDB変更と想定する確認先を結びます。検査0件の成功、コードだけ戻して新データを読めない例、退避点以後の書込が失われる例を分けます。 |

## UNHARNESS自身の提供と保守

| 比較先と確認版 | 見落としやすい点 | 既存の候補との分担・試験案 |
| --- | --- | --- |
| [MCP Registry](https://github.com/modelcontextprotocol/registry/blob/4fff315d9cf2fddd9816d54b41f6d5999712f173/docs/reference/server-json/official-registry-requirements.md#L112-L115) · [Apache-2.0移行中・旧MIT混在、文書CC BY 4.0](https://github.com/modelcontextprotocol/registry/blob/4fff315d9cf2fddd9816d54b41f6d5999712f173/LICENSE) | 登録情報の有効・非推奨・削除は、実行中のサーバーや利用者端末の状態とは別です。 | **F-012・016・040／AT-15・68・69**　MCP SDKやInspectorの疎通確認に、旧クライアント、手動設定、手元の固定版を加えます。掲載を終了しても旧接続先が残る場合の移行案内・利用権・実利用を追います。公開登録は任意です。 |
| [Kill Bill](https://docs.killbill.io/latest/entitlement_subsystem) · [Apache-2.0](https://github.com/killbill/killbill/blob/ff0dfcf7d5406ae31ab88e87e5754ed940f36e36/LICENSE) | 利用権、契約変更、課金の停止状態を独立に扱えます。 | **F-016・029／AT-20・37・68**　Stripeの決済通知とOpenFGAの権限判定を突合します。失効したUNCODEの遅延通知でMCP単体まで停止しないか、解約受付日と利用終了日が異なる場合に新規有料実行だけを正しく制御できるか試します。 |
| [Lago](https://getlago.com/docs/guide/events/ingesting-usage) · [AGPL-3.0、本体](https://github.com/getlago/lago/blob/3a56e4a8910dc379553bd8d7b9be13a45372c4e1/LICENSE) | ClickHouseを使う計量では、同じ取引IDを異なる発生時刻で再送すると別件になり得ます。一括受付に成功しても未登録契約の明細が後段で除外される場合があります。 | **F-016・018・029／AT-23・37・68**　OpenMeterと同じ計量領域です。元の発生時刻・契約版・計量項目を固定し、締めをまたぐ再送、訂正、受付後の欠落を明細と照合します。二重請求と未計上を別に検出します。 |
| [Pyrra](https://pyrra.dev/) · [Apache-2.0](https://github.com/prometheus-community/pyrra/blob/fe2acd4aaefdd51efb60c06d0ccc5b752d6c8b97/LICENSE) | 複数の時間幅で、許容できる失敗の量がどの程度消費されたかを観測します。 | **F-012・040／AT-15・49**　OpenTelemetryの収集とAlertmanagerの通知の間で、接続、正当な依頼の受付、結果の再照会を分けて試算します。手元の実行機停止、サービス側障害、正当な拒否、観測なしを分けます。契約上の保証値は設定しません。 |
| [cState](https://github.com/cstate/cstate/blob/7fc49386aa45840535a98524ea0406191231d7ad/README.md#L65-L80) · [MIT](https://github.com/cstate/cstate/blob/7fc49386aa45840535a98524ea0406191231d7ad/LICENSE.md) | 障害記録を対象サービス別に公開できる静的な状況ページです。社内通知や個別の問い合わせとは読者が異なります。 | **F-040／AT-49・54・69**　Chatwootの個別受付とAlertmanagerの内部通知を補います。認証・管理画面が停止しても利用者が別経路で対象、回避策、次回更新時刻、復旧結果を確認でき、顧客名や実行ログが出ないかを模擬します。外部公開は行いません。 |
| [Velero](https://velero.io/docs/v1.18/restore-reference/) · [Apache-2.0](https://github.com/velero-io/velero/blob/382de74e741a3e857d9b26898cb2186a773ce358/LICENSE) | Kubernetesの復元では既存資源の多くを既定で飛ばし、サービスアカウントは統合を試みます。新旧の状態が混在し得ます。 | **F-028・029・040／AT-35・36・38・69**　resticのデータ復元と権限・接続先の再照合を分けます。解約前の控えを復元しても、旧資格、失効済み契約、消去済みデータ、撤回版を利用者に再公開しないか試します。Kubernetesの導入は前提にしません。 |

## 比較を始める順序

1. **移設前後を照合する**　検査が0件になる例を作り、対象の登録漏れ、旧版への接続、未受領と復元後の再適用を比較します。
2. **配備と保守**　[既存の隔離試行](reuse.md)ではMCPからの再照会、模擬の製品別失効や一部配備を試しました。契約と計量の締め、旧クライアントの再接続、障害告知を組み合わせ、証拠が欠けた段階だけを未確認にします。
3. **運用後**　配備先や契約が増えてから、既存記録で逆引きできなかった件数、検査時間、常駐費、保守の手間を比較します。追加候補は同じ負例で改善が確認できた範囲に絞ります。照合の仕方だけを取り入れられる場合、外部サービスやSDKの導入は見送ります。
