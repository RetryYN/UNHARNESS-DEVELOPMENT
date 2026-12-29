# 計算資源の管理

公開文献から試験条件を探すための索引です。リンクは比較対象の版を示します。ここでの問いと試験案は UNHARNESS のもので、リンク先が試験に合格したという意味ではありません。

## physical-slot

端末の別名や構成更新が同一資源を重複させる。同じ物理資源を二つの実行先名で登録した場合と別々の実体を登録した場合で、同時予約、再起動、旧解放の遅着を試す。

観測対象はホスト側の資源対応と構成世代、占有数、再利用可能になった時刻、別端末の進行です。

- [NVIDIA/go-nvml の資料](https://github.com/NVIDIA/go-nvml/blob/d8926450596cd05419bc23354cccea439d663680/README.md#L24-L35)
- [NVIDIA/k8s-device-plugin の資料](https://github.com/NVIDIA/k8s-device-plugin/blob/c1969123a5d3b48578b2f624871eed5b0a2273a3/README.md#L369-L385)
- [kubernetes-sigs/dra-driver-nvidia-gpu の資料](https://github.com/kubernetes-sigs/dra-driver-nvidia-gpu/blob/a624b6ac73a97dfb4a2fc9fab2b5aa19967f3b7e/README.md#L1-L39)

## runtime-drift

固定版と実際に使える版・環境がずれる。管理側を固定したまま実行側だけを更新し、再発見の前後で同じ入力を渡す。観測できない条件も混ぜる。

観測対象は起動した実体、設定と観測の世代、再発見結果、切戻し後の利用経路です。

- [NVIDIA/nvidia-container-toolkit の資料](https://github.com/NVIDIA/nvidia-container-toolkit/blob/ff29e97a55e63ee3a8ac2775ef43ad0e7147f90b/README.md)
- [NVIDIA/DCGM の資料](https://github.com/NVIDIA/DCGM/blob/1af5aebcfd6ba86c99088ef3d3cb3c8041b36c54/README.md)

## progress

初期化と停止、親終了と資源解放の区別がつかない。長い初期化、処理中の進捗停止、親終了後に子が残る状態を別々に作り、再開を指示する。

観測対象は段階別の進捗、子の生存、停止受領、再起動と資源の解放、正常時の待機です。

- [NVIDIA/nvidia-resiliency-ext の資料](https://github.com/NVIDIA/nvidia-resiliency-ext/blob/3fca07dad0020c802f4e4bb0fae990a1426f65f8/README.md#L11-L24)

## compute-path

転送や初回準備とCPUへの切替で計算単体の優劣が逆転する。小入力と大入力で、初回・連続・計測器なし・アクセラレータなしの条件を固定して比較する。

観測対象は実際の処理経路、内容差、準備、転送、計算、回収、最大使用量と欠測です。

- [NVIDIA/nvbandwidth の資料](https://github.com/NVIDIA/nvbandwidth/blob/96b7eede230ed274be8ece738234d464c2a79d4b/README.md#L1-L15)
- [NVIDIA/cudf の資料](https://github.com/NVIDIA/cudf/blob/cb164b69a7bd731204b66f422a737d91dbdb5b1e/README.md)
- [NVIDIA/nvImageCodec の資料](https://github.com/NVIDIA/nvImageCodec/blob/66a43a0f88de8896392e58b2027ea6e8cf4b7a25/README.md#L19-L63)

## serving

推論経路の変更でモデル版・宛先・実消費がずれる。隔離した二つの模擬実行先に異なるモデル版を置き、切替中の応答消失と旧版への再送を試す。

観測対象は依頼の版、実際の処理先、初回応答と最終受領、費用、回復結果です。

- [triton-inference-server/server の資料](https://github.com/triton-inference-server/server/blob/96069df7d0bb155233858923ec20de1ec9d29bf8/README.md)
- [ai-dynamo/dynamo の資料](https://github.com/ai-dynamo/dynamo/blob/e219b0d085d7d4095b8a20e7c5e00bb617ddac2c/README.md)
