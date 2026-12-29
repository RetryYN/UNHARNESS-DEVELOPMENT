# 評価方法

公開文献から試験条件を探すための索引です。リンクは比較対象の版を示します。ここでの問いと試験案は UNHARNESS のもので、リンク先が試験に合格したという意味ではありません。

## skills

スキルの発見と効果が担当・モデル・版で変わる。同じ課題をスキルなし、現行、候補で順序を変えて試す。不要な課題を混ぜ、担当を替えた条件も別に残す。

観測対象は一覧・読込・発動、未見課題の独立採点、受領・手戻り・時間と費用。未発動と欠測を分けるです。

- [NVIDIA/SkillEvaluator の資料](https://github.com/NVIDIA/SkillEvaluator/blob/54511aaf6cc45d29ba01c19478c536e8de55355c/README.md)

## egress

手元処理にも付随する通信と切断中の送信待ちがある。外部通信を模した受け口で検査、依存照会、統計送信を個別に切り替え、切断中に同意を取り消して再接続する。

観測対象は許可の版、宛先別の実送信、残ったキュー、記録の開示範囲、削除対象と受領です。

- [NVIDIA/NeMo-Relay の資料](https://github.com/NVIDIA/NeMo-Relay/blob/bc273047b688bbc3c0b84113976c68b4c86f9a9d/README.md)

## provider-change

連携の更新や廃止で根拠・履歴の参照が切れる。旧連携を取り外し、別担当から同じ版の根拠、期限切れの根拠、別案件の参照を読み直す。

観測対象は旧経路への試行、権限と版、引継ぎの欠落、再構築した内容の一致です。

- [NVIDIA-NeMo/labs-OO-Agents の資料](https://github.com/NVIDIA-NeMo/labs-OO-Agents/blob/a621dfec587dd91f64170a6a9d12502422c098f2/README.md)

## useful-results

単体合格や応答増が実際に使える成果に結び付かない。同じ利用機会と時間窓で、単体試験と空の利用先での再照会を比べる。重複、未受領、誤答を混ぜる。

観測対象は正しい一意な期限内受領、未処理・不明、負荷、再送と原価です。

- [NVIDIA/swe-serve の資料](https://github.com/NVIDIA/swe-serve/blob/065e4a8284997f1374d467c1f542d34775e0c686/README.md)
- [ai-dynamo/aiperf の資料](https://github.com/ai-dynamo/aiperf/blob/9e90db48bdb5040230b0149987da0b8051b53396/docs/tutorials/goodput.md)

## compute-path

転送や初回準備とCPUへの切替で計算単体の優劣が逆転する。小入力と大入力で、初回・連続・計測器なし・アクセラレータなしの条件を固定して比較する。

観測対象は実際の処理経路、内容差、準備、転送、計算、回収、最大使用量と欠測です。

- [NVIDIA/cuda-rust の資料](https://github.com/NVIDIA/cuda-rust/blob/42786cc8aaf83bbaa2dafc9eedb1a82eb366f88e/README.md)
- [NVIDIA/NVTX の資料](https://github.com/NVIDIA/NVTX/blob/aeda87dd3a913acce29407b6555ddebff98a9e53/README.md)
- [NVIDIA/warp の資料](https://github.com/NVIDIA/warp/blob/39433fae3470d30b0de570652ebedbf2595583b2/README.md)

## evidence-input

資料の欠落や同じ出所の例の重複で独立性を失う。表と本文で条件が異なる資料、同一原本に由来する別名の事例、未読ページを混ぜて要件と試験を復元する。

観測対象は出典、版、ページ、抽出漏れ、同一原因の重なり、未見例の内訳です。

- [NVIDIA-NeMo/Curator の資料](https://github.com/NVIDIA-NeMo/Curator/blob/267df4196076dd429bf11679b7003722732459ac/README.md)
- [NVIDIA/NeMo-Retriever の資料](https://github.com/NVIDIA/NeMo-Retriever/blob/3f8f21bf084d5fdc3564224a94812c13f14c5cdf/README.md)
