# 開発ツールの先行事例

公開文献から試験条件を探すための索引です。リンクは比較対象の版を示します。ここでの問いと試験案は UNHARNESS のもので、リンク先が試験に合格したという意味ではありません。

## egress

手元処理にも付随する通信と切断中の送信待ちがある。外部通信を模した受け口で検査、依存照会、統計送信を個別に切り替え、切断中に同意を取り消して再接続する。

観測対象は許可の版、宛先別の実送信、残ったキュー、記録の開示範囲、削除対象と受領です。

- [mozilla/glean の資料](https://github.com/mozilla/glean/blob/5be320cc640cfd438166f6b72bdacc6e4346dd13/docs/user/reference/general/toggling-collection-status.md#L10-L33)

## runtime-drift

固定版と実際に使える版・環境がずれる。管理側を固定したまま実行側だけを更新し、再発見の前後で同じ入力を渡す。観測できない条件も混ぜる。

観測対象は起動した実体、設定と観測の世代、再発見結果、切戻し後の利用経路です。

- [microsoft/winget-cli の資料](https://github.com/microsoft/winget-cli/blob/3cd30920bb9b603bf350f92ec8578a9be9d68543/README.md)

## progress

初期化と停止、親終了と資源解放の区別がつかない。長い初期化、処理中の進捗停止、親終了後に子が残る状態を別々に作り、再開を指示する。

観測対象は段階別の進捗、子の生存、停止受領、再起動と資源の解放、正常時の待機です。

- [uber-go/goleak の資料](https://github.com/uber-go/goleak/blob/b656bfda2fbf4f4964e1d9349840a72169224d88/README.md#L15-L75)

## hidden-inputs

前回は存在しなかった設定や暗黙の依存で再利用の前提が変わる。追跡対象を同じに保ち、未存在だった設定、列挙先の規則、道具の版、無関係な別案件だけを一つずつ変更して全件と比較する。

観測対象は検査母数、読込・存在確認・列挙、必須の新規実行、見逃し、誤許可と観測込みの総時間です。

- [microsoft/BuildXL の資料](https://github.com/microsoft/BuildXL/blob/620c843ccee9439af3223de8b28f9899ec7b8de7/Documentation/Wiki/Advanced-Features/Two-Phase-Cache-Lookup.md#L218-L275)
- [bazelbuild/bazel の資料](https://github.com/bazelbuild/bazel/blob/20e2e123ec6ffd4010a6f61876d5a27d3baf8363/README.md)
- [meta/buck2 の資料](https://github.com/meta/buck2/blob/44255c78c05e4bde7890c62cd6eecf10ec9e73d3/docs/users/advanced/deferred_materialization.md#L8-L32)

## watch-gap

通知に欠番があり未変更を立証できない。同一範囲を連続監視した場合、イベントの欠番、再起動、再走査ができない場合を比較する。

観測対象は監視範囲と再開点、原本との突合、再利用した範囲と再検査の数です。

- [meta/watchman の資料](https://github.com/meta/watchman/blob/998968ac8c6dc7fcbafa1d08abdce15bf9469f2f/README.markdown)

## interleaving

置換比較で競合順や副作用が変わる。同一入力で旧版と候補を隔離比較し、予約と解放、応答と再送の順を入れ替える。候補側を途中で外して再生する。

観測対象は失敗した順序と版、差分、受け手側の外部作用、再実行時間と二重処理です。

- [awslabs/shuttle の資料](https://github.com/awslabs/shuttle/blob/401a2b83305807e6d8ea8e46a7fb518d4c6fc272/README.md)
- [github/scientist の資料](https://github.com/github/scientist/blob/2cd5c16210a4f4c938f48395b2860ebe0ccf56e7/README.md#L18-L33)

## pressure

並列化の効果が待ち行列や復旧時の集中で消える。総量をそろえ、平準化、一斉投入、部分障害からの復帰で並列数を変え、停止と照会も試す。

観測対象は流入、待ちの最古時刻、未処理件数、拒否、復旧用の余力、実受領です。

- [Netflix/concurrency-limits の資料](https://github.com/Netflix/concurrency-limits/blob/78a74b9878d38c4c048b0304ce12a162ab7b7222/README.md#L3-L67)
- [alibaba/Sentinel の資料](https://github.com/alibaba/Sentinel/blob/a3f40ba8e900c8489bd520274739f17235a7721c/README.md#L13-L31)
- [linkedin/Burrow の資料](https://github.com/linkedin/Burrow/blob/66bdb0566fdeb14251a53eb7f6cb4ed4036d16ed/README.md#L10-L20)
- [cloudflare/pingora の資料](https://github.com/cloudflare/pingora/blob/cdf55a0f6e9daa73f4814e11e0ca88ea8069b77d/README.md#L10-L59)

## evidence-input

資料の欠落や同じ出所の例の重複で独立性を失う。表と本文で条件が異なる資料、同一原本に由来する別名の事例、未読ページを混ぜて要件と試験を復元する。

観測対象は出典、版、ページ、抽出漏れ、同一原因の重なり、未見例の内訳です。

- [docling-project/docling の資料](https://github.com/docling-project/docling/blob/1e2a3945af208aed7074a92f6db3228ffa04b90e/README.md#L153-L163)

## migration

移設前後の総件数だけでは欠落や遅着を識別できない。総件数が同じ入替え、更新中の切替、旧側書込みの遅着、切戻しを別々に試す。

観測対象は元と引受先のキー・内容、移行時点、反映漏れ、残った書込みと再開位置です。

- [awslabs/deequ の資料](https://github.com/awslabs/deequ/blob/7e78086086504544aaa5c561931cb87e9f286aa3/README.md#L49-L101)
- [Shopify/ghostferry の資料](https://github.com/Shopify/ghostferry/blob/4231d8090674747a1f945960ac3358e1066cb5c2/docs/technicaloverview.md#L25-L69)

## editor

別の製品や切断した画面へ状態が混ざる。異なるテーマの二つの画面を開き、片側に未保存の編集を残したまま切断、別端末での変更、再接続を行う。

観測対象は対象の識別子、見た目と操作の範囲、保存先、未反映差分、再接続時の競合です。

- [adobe/spectrum-web-components の資料](https://github.com/adobe/spectrum-web-components/blob/60b3c22158f815825bfcf17b039b6bae8fc22b47/README.md)
- [microsoft/FluidFramework の資料](https://github.com/microsoft/FluidFramework/blob/9b108b0febda1b83f3dbd3746c18634b4fb5a2f4/README.md)
