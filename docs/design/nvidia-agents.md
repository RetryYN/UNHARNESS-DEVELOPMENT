# エージェントの実行条件

公開文献から試験条件を探すための索引です。リンクは比較対象の版を示します。ここでの問いと試験案は UNHARNESS のもので、リンク先が試験に合格したという意味ではありません。

## handoff

担当の交代で制約の単位・強制する場所が変わる。残り2回の委任を同じ単位の担当、反復回数しか扱えない担当、外側で同等に制限できる担当へ順に渡し、別案件も動かす。

観測対象は引受先の実効権限、上限の対象と単位、残量、実際の起動数と別案件の結果です。

- [NVIDIA/NeMo-Fabric の資料](https://github.com/NVIDIA/NeMo-Fabric/blob/2c882de422e118c849a820010bb3b81034f33a85/README.md)
- [ai-openshell/openshell の資料](https://github.com/ai-openshell/openshell/blob/b6052a17635092513eced8573c75310377bdf6a6/README.md#L17-L46)

## skills

スキルの発見と効果が担当・モデル・版で変わる。同じ課題をスキルなし、現行、候補で順序を変えて試す。不要な課題を混ぜ、担当を替えた条件も別に残す。

観測対象は一覧・読込・発動、未見課題の独立採点、受領・手戻り・時間と費用。未発動と欠測を分けるです。

- [NVIDIA-NeMo/nemo-helix の資料](https://github.com/NVIDIA-NeMo/nemo-helix/blob/a3dbe53d461b5e17e053d6f5eff04ad3351147f7/README.md#L123-L155)

## tool-result

応答形式が同じ別の処理を取り違える。2件の同名ツール呼出しを同時に出し、識別子付きの応答の順序・内容・再送を切り替える。

観測対象は元の依頼、許可範囲、受取先、応答元と返却した記録です。

- [NVIDIA-NeMo/Guardrails の資料](https://github.com/NVIDIA-NeMo/Guardrails/blob/7b101d48becbc26fcd3c43a886200bc418e8a09c/README.md#L29-L52)

## egress

手元処理にも付随する通信と切断中の送信待ちがある。外部通信を模した受け口で検査、依存照会、統計送信を個別に切り替え、切断中に同意を取り消して再接続する。

観測対象は許可の版、宛先別の実送信、残ったキュー、記録の開示範囲、削除対象と受領です。

- [NVIDIA/SkillSpector の資料](https://github.com/NVIDIA/SkillSpector/blob/c41a67a6e4a1832d0af964e4880f3f930863f602/README.md#L34-L48)

## provider-change

連携の更新や廃止で根拠・履歴の参照が切れる。旧連携を取り外し、別担当から同じ版の根拠、期限切れの根拠、別案件の参照を読み直す。

観測対象は旧経路への試行、権限と版、引継ぎの欠落、再構築した内容の一致です。

- [NVIDIA/NeMo-Agent-Toolkit の資料](https://github.com/NVIDIA/NeMo-Agent-Toolkit/blob/c4baaec16e4fafeead9ca2b37cb4cb552ebdba05/README.md#L20-L26)

## runtime-drift

固定版と実際に使える版・環境がずれる。管理側を固定したまま実行側だけを更新し、再発見の前後で同じ入力を渡す。観測できない条件も混ぜる。

観測対象は起動した実体、設定と観測の世代、再発見結果、切戻し後の利用経路です。

- [NVIDIA/NemoClaw の資料](https://github.com/NVIDIA/NemoClaw/blob/a6e59ea93a6e7fda0641fa7e83abe106f5721b19/README.md#L11-L57)
