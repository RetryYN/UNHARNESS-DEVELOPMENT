# 研究の再現手順

計算と仮説を検証する実験です。リポジトリ直下で Python 3.12 以降を使い、各試験ファイルを別のプロセスで起動します。同名のモジュールが複数あるため、ディレクトリをまたいで一度に import しないでください。

## まず試す

```sh
python3 -B -m unittest discover -s experiments/research/design -p 'test_slot_wait_probe.py'
python3 -B -m unittest discover -s experiments/research/simulation -p 'test_ledger74.py'
python3 -B -m unittest discover -s experiments/research/simulation/cpu93 -p 'test_follow.py'
python3 -B -m unittest discover -s experiments/research/simulation/roots83 -p 'test_roots.py'
```

標準の test_*.py は [PR 回帰試験](../../tools/pr_regression.py) が収集します。再試行と権限の判定は合成入力、一時的な台帳、メモリ内の経路を使います。実際の配備や実行を許可する機能はありません。入力・実測・実行環境の特定につながる情報は、公開用のファイルやログに追加しないでください。

|場所|確かめられること|結果を読むときの注意|
|---|---|---|
|[設計](design/)|競合、待機、予約、処理の順序、選択・再現の比較|実在する案件や人の履歴は復元しません。|
|[負荷と順序](lean45/)・[直列処理](nonparallel/)|入力の大きさと組合せ、並列化できない作業の影響|合成ケースによる感度の確認です。|
|[シミュレーション](simulation/)|台帳、配送、回線、資源上限、モデルと観測の整合性|実機の回線速度や障害率を表しません。|
|[境界の診断](simulation/roots83/)・[観測順序](simulation/chimera78/)|どの段階で重複したか、何を次に観測すれば原因を区別できるか|同じ合計値を生む別の原因が残ります。|
|[設計判定](simulation/accept86/)・[CPU 予測](simulation/cpu93/)|順序の入替え、再試行、予測と配分の比較|合成データと、別途採取する実測値を区別します。|

## 合成入力を使って比較する

```sh
python3 -B experiments/research/simulation/accept86/accept.py check
python3 -B experiments/research/simulation/accept86/check90.py check
python3 -B experiments/research/simulation/accept86/check91.py check
python3 -B experiments/research/simulation/accept86/check92.py check
python3 -B experiments/research/simulation/polish76/verify.py
python3 -B experiments/research/simulation/chimera78/run.py
python3 -B experiments/research/simulation/chimera78/second.py
python3 -B experiments/research/simulation/cpu93/study.py score
python3 -B experiments/research/simulation/cpu93/follow.py score
```

設計判定では事前に固定した合成シナリオと予測を照合し、独立した配送・台帳の処理で観測を再計算します。CPU 予測の標準例は規則から作る時間系列です。合成入力で手順が再現できても、実環境での予測精度の保証には使えません。

### 自分の環境で計測する場合

CPU の計測は任意です。計測値は標準出力に出るので、ソースツリーの外に作った新しい専用ディレクトリに保存します。同じ Python と同じ入力条件で予測を先に固定します。次は POSIX シェルでの例です。

```sh
panel=$(mktemp -d)
sim=experiments/research/simulation
python3 -B "$sim/accept86/cpu86.py" forecast > "$panel/cpu-pred.json"
python3 -B "$sim/accept86/cpu86.py" observe > "$panel/cpu-obs.json"
python3 -B "$sim/cpu93/study.py" calibrate > "$panel/cal93.json"
python3 -B "$sim/cpu93/study.py" forecast --inputs "$panel" > "$panel/forecast.json"
python3 -B "$sim/cpu93/study.py" observe > "$panel/observed.json"
python3 -B "$sim/cpu93/study.py" score --inputs "$panel"
```

この手順は時間と CPU を消費します。--inputs を指定すると指定先にある JSON だけを読み、必要なファイルが欠けていれば停止します。未指定の score は合成例を再生成します。直前に測定した出力を自動で取り込むことはありません。

## 任意の比較

- 数値計算の追加試験は、必要なパッケージを用意した独立環境で [check_math40.py](design/check_math40.py)（NumPy、SciPy）と [check_adaptive.py](design/check_adaptive.py)（NumPy、scikit-learn）をそれぞれ実行します。
- [順序と確率](simulation/cross77/)の通常の比較は標準ライブラリで行います。[制約検査](simulation/mutual75/)や[二つの参照モデル](simulation/polish76/)の結果と同様に、同梱の合成例での比較と外部ツールの再実行は別々に記録します。
- 外部照合には別途準備したツールと対応するモデル定義が必要です。SPIN、Alloy、Java Pathfinder、Coyote、PRISM、P、TLC 用の定義は [入力一覧](simulation/optional_inputs.py) にある相対名と内容の照合値で指定します。UNHARNESS_MODEL_DIR には手元の入力ディレクトリの絶対パスを設定します。定義やツール本体を取得する機能はありません。
- 外部照合は目的に合うツールと入力の出所を確認したうえで、資格情報と外部通信を使わない一時環境で実行してください。標準試験は外部ツールを起動しません。実行時の診断、スケジュール、計測記録は手元に保管します。
