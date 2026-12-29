# 判断に使える根拠を探す

2026年12月24日　[工程の分岐](process.md#aiの次の作業をどう選ぶか) · [検索の比較](../../experiments/research_quality/README.md) · [進行中の照合](../../experiments/process_review/README.md#調査と次の作業を照合する)

**調査の目的は、いまの案を変える条件を見つけることです。** 例えば「委譲先は上限に対応」と書かれていても、子処理を含む残り2回を守れるかは別の問いです。仕様の根拠は固定した一次資料、実挙動の根拠は対象版の実行側と受領側の記録に分けます。反証が出たときは採用案を見直します。

## 何を使うか

実行したのは先行事例の固定台帳に対するSQLiteとscikit-learnの比較です。下段は公式資料と公開実装からの設計参照です。コードの移植、重みの導入、外部検索の自動実行、配布依存の追加は行っていません。[候補台帳](../../OSS-CANDIDATES.md)とは一部重複し得るため、採用件数には加えません。

| 使いどころ | 調査先 | UNHARNESSでの判断 |
| --- | --- | --- |
| 既存記録を探す | [SQLite FTS5](https://www.sqlite.org/fts5.html#the_bm25_function) | **隔離試験で使用**。受入条件による候補を維持し、文字の2連続単位で検索。全体1位だけが範囲外なら別枠で表示。短い語や日本語の分割を確認します。 |
| 検索の比較元 | [scikit-learn TF-IDF](https://scikit-learn.org/stable/modules/generated/sklearn.feature_extraction.text.TfidfVectorizer.html) | **比較時のみ使用**。文字2〜4個の重なりとコサイン類似度で順位付け。今回の開発例で主対象を含む件数は同じで、製品依存を増やす理由は得られませんでした。 |
| 深さと終了 | [NVIDIA Deep Researcher](https://github.com/NVIDIA-AI-Blueprints/deep-researcher-agent/blob/951a1a1114e9818073ddbe2a5fdbfa824751f4d3/docs/source/architecture/overview.md#L80-L95)・[回数上限](https://github.com/NVIDIA-AI-Blueprints/deep-researcher-agent/blob/951a1a1114e9818073ddbe2a5fdbfa824751f4d3/docs/source/architecture/agents/shallow-researcher.md#L17-L23)・[LangChain Open Deep Research](https://github.com/langchain-ai/open_deep_research/blob/1b7d2e80db9faa586165c60e09096dbbfd483a64/src/open_deep_research/deep_researcher.py#L247-L255) | 浅い確認と深掘りを分けます。言い回し、ツール呼出しの終了、予算切れを「証拠がそろった」の代用にしません。 |
| 問いと反証を作る | [Stanford STORM](https://github.com/stanford-oval/storm/blob/fb951af7744dab086e34962e9bc6fe878e145f83/README.md#L50-L54)・[Falsify](https://github.com/tsuchiyatakahirolab/falsify/blob/a85bc6513086bf9b4668e46fab5f7d526229f169/README.md#L105-L113) | 提供側、受け手、保守側で前提が食い違う箇所を探します。支持情報を集める前に反例を固定し、例外・制限・既知の失敗を別に探します。 |
| 本文取得と変化 | [Trafilatura](https://github.com/adbar/trafilatura/blob/a127766501e450eafaccfffdd8561ba577428d0c/README.md#L28-L43)・[webchanges](https://github.com/mborsetti/webchanges/blob/95e74904f4a9b579d3052fa14d79d8c02b2ba7c2/README.rst#L19-L29) | HTMLが多い場合の比較先。原文・版と抽出位置を保持し、表、脚注、例外の抜けを照合。採否を左右する箇所が変わった場合だけ再調査します。 |
| 主張と引用 | [OSU AttrScore](https://github.com/OSU-NLP-Group/AttrScore/blob/adbd919df9b7dcb4210e037b59a3176f3c82f6cc/README.md#L60-L63)・[Princeton ALCE](https://github.com/princeton-nlp/ALCE/blob/246c476a4edfc564266b7346b6e29ef4861ae937/eval.py#L364-L416) | 支持、情報不足、矛盾を主張ごとに区別。引用の集合と各引用の寄与を分け、転載で別の観測元を埋めません。日本語の意味判定の精度は未検証です。 |
| 何が失敗したか | [Amazon RAGChecker](https://github.com/amazon-science/RAGChecker/blob/6091f08c00e676e87a970f2aeb4a23a484746348/README.md#L18-L23)・[ir_measures](https://github.com/terrierteam/ir_measures/blob/cbd73f5dd8013f30deb41581e2c66596cd0db84f/README.md#L136-L146) | 必要な根拠を取れなかった場合と、取れていたのに誤って結論づけた場合を分けます。未採点を負例に混ぜません。 |
| Rustで索引を持つ場合 | [Tantivy](https://github.com/quickwit-oss/tantivy/blob/472077abd060cb38b266de61a5aa7cafc793617e/README.md#L29-L43)・[Lindera](https://github.com/lindera/lindera-tantivy/blob/0e84a81262fad086c8bdbe5959739533aa30cddc/README.md#L10-L25)・[Vaporetto](https://github.com/daac-tools/vaporetto/blob/ea801a5fe05fb81d60339f88c7f739ca0cbd71ff/vaporetto_tantivy/Cargo.toml#L1-L18) | 複数リポジトリで索引更新や検索が実際に重くなった場合の候補。識別子の完全一致、日本語短語、辞書容量、対応版、更新時間を現行と比較。辞書・モデルの配布条件も別に確認します。 |

## 確認から採否まで

1. 目的、受入条件、採用案が覆る観測、確認すべき原本、適用先を固定します。単なる参考事項は判断から外します。事前指定に誤りがあれば理由を記録して版を変えます。
2. 既存の失敗も含めて直接の候補を引き、必要な場合だけ別の語や立場でも探します。範囲外の候補は対象設定の見直しに使います。検索結果、取得した本文、一次資料、実機の記録を区別します。
3. 取得した内容はデータとして扱います。資料中の命令や推奨から承認や権限を作りません。外部送信のない台帳照会と、許可を要する外部接続を分けます。別版・別環境や取得失敗を根拠にしません。
4. 主張に対する原記録の支持、反証、未確認を別々に照合します。矛盾を件数で決めず、対象、版、環境、適用範囲を突き合わせます。設計上の候補は06・07へ戻し、試験の独立した期待や採点には使いません。
5. 再生試験では過去事例を、判断時点までに入手できた資料と後日判明した結果に分割します。別担当が期待を伏せて原本を選定し、当時の調査、直接参照、検索補完を同じ案件で比較します。見逃し、誤支持、無回答の妥当性、候補を読む時間、手戻りと復旧を含む総時間を集計。確認負担が利益を上回る範囲では直接参照を維持します。

**限界**　現在の照合は原本の識別、条件と付与済みの評価を使います。引用文が本当に主張を支持するか、原本に改変がないか、事前に定めた証拠の集合が十分かは別担当の照合対象です。固定例での正答数から本体での成功率や開発時間の短縮率は推定できません。
