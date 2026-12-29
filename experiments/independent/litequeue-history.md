# F-008　LiteQueueから拾った再送・中断の反例

2026年12月24日　[対象の設計とAT-09・10](../../docs/design/features/F-008.json) · [比較入力](../../docs/design/examples/execution-parts.json) · [LiteQueue 0.14](https://github.com/litements/litequeue/blob/9e286af166f1c483057e28ab5fb45e1c38943f21/pyproject.toml#L1-L4) · [MIT](https://github.com/litements/litequeue/blob/9e286af166f1c483057e28ab5fb45e1c38943f21/LICENSE)

**採否は挙動の参照に限定します。** 固定版 `9e286af166f1c483057e28ab5fb45e1c38943f21` では、移行前に担当が取得した仕事が更新後に再び受付可能になります。更新後の待ち行列だけで未起動とは判断できません。UNHARNESSでは受付・実行・消費の記録を残し、実行先の証拠と照合します。

## 履歴から設計へ戻す点

| 変更の根拠 | 固定版での確認 | UNHARNESSで試す反例と判定 |
| --- | --- | --- |
| [Issue #22](https://github.com/litements/litequeue/issues/22)は調査時点で未閉鎖。旧担当の完了で新担当の仕事まで終了する報告があり、その後の[変更](https://github.com/litements/litequeue/commit/44225b1143da12038243a0628c15f5c813481e34)で取得世代を導入 | [取得](https://github.com/litements/litequeue/blob/9e286af166f1c483057e28ab5fb45e1c38943f21/src/litequeue/__init__.py#L554-L609)ごとに `claim_id` が増え、[完了処理](https://github.com/litements/litequeue/blob/9e286af166f1c483057e28ab5fb45e1c38943f21/src/litequeue/__init__.py#L668-L695)は現在の世代と状態を照合。[旧担当の処理や外部作用は残り得ます](https://github.com/litements/litequeue/blob/9e286af166f1c483057e28ab5fb45e1c38943f21/docs/message_claim_ids.md#L160-L172) | AT-10・33。再割当後に旧担当の完了を遅着させます。現担当の確定結果を変えず、旧担当の起動と消費の証拠は照合に残します。 |
| [Issue #23](https://github.com/litements/litequeue/issues/23)の件数不一致を[PR #28](https://github.com/litements/litequeue/pull/28)で修正 | [件数の実装](https://github.com/litements/litequeue/blob/9e286af166f1c483057e28ab5fb45e1c38943f21/src/litequeue/__init__.py#L849-L871)では `qsize()` と `empty()` が待機分を数え、`active_count()` は取得済みも含みます | AT-10・32。待機0、取得済み1で再起動。待機0を根拠に完了扱いにしたり、予約を解放したりしません。 |
| [Issue #7](https://github.com/litements/litequeue/issues/7#issuecomment-5020399643)で複数キュー対応の複雑化を指摘。[Issue #19](https://github.com/litements/litequeue/issues/19)と[変更](https://github.com/litements/litequeue/commit/cb450d6e260d9a8686ecf52cd5fa05b0ace865e7)で1 DB・1キューへ変更 | [別ファイル間の限界](https://github.com/litements/litequeue/blob/9e286af166f1c483057e28ab5fb45e1c38943f21/docs/idempotency.md#L144-L155)と[整理時の削除](https://github.com/litements/litequeue/blob/9e286af166f1c483057e28ab5fb45e1c38943f21/src/litequeue/__init__.py#L873-L889)を確認。完了行と一緒に再送キーが消えます | AT-09。完了後の整理と応答消失を組み合わせ、同じキーを再送。保持中は元の受付へ戻し、識別不能ならその依頼の起動を保留します。 |
| [取得世代の導入](https://github.com/litements/litequeue/commit/44225b1143da12038243a0628c15f5c813481e34)後に[時刻の保存単位を再変更](https://github.com/litements/litequeue/commit/6df44cd7c513cd713d5a4fca980ff0fca4e5f0c9) | 0.12形式からの[移行処理](https://github.com/litements/litequeue/blob/9e286af166f1c483057e28ab5fb45e1c38943f21/src/litequeue/migrations.py#L33-L78)と[移行試験](https://github.com/litements/litequeue/blob/9e286af166f1c483057e28ab5fb45e1c38943f21/tests/test_release_migrations.py#L393-L425)で、旧 `LOCKED` が `READY` に戻り、取得世代は0、再送キーと取得時刻は未設定です。[時刻変換で端数も変わり得ます](https://github.com/litements/litequeue/blob/9e286af166f1c483057e28ab5fb45e1c38943f21/docs/message_claim_ids.md#L183-L200) | AT-10。取得直後の更新を試し、AT-35・36の管理機切替・復元でも未決処理を確認。実行IDと元の担当・受理記録から照合し、状態や時刻だけで再実行しません。起動が未確認の間は当該処理の追加起動0件を確認します。 |

## 固定版と受理先を別々に実行した結果

[隔離試行の手順](../reuse/README.md)で、Python 3.12.16、SQLite 3.55.0、固定した2ファイルのハッシュを確認し、[5件](../reuse/test_queue.py)が通過しました。うち追加した2件は、保証を破る条件が再現するかを確かめています。

| 操作 | 結果 | 判断 |
| --- | --- | --- |
| 0.12の表定義で待機・処理中・完了を各1件作り、固定版で開く | 待機2、処理中0、完了1。元の処理中を再取得でき、取得世代は0から1へ。入力時刻の例では末尾の1nsが消失 | 行の状態、取得世代、時刻だけでは過去の起動を復元できない |
| 1件だけ投入して取得 | `empty()=True`、`qsize()=0`、`active_count()=1` | 待機件数を実行枠の解放条件から外す |

[UNHARNESS側の試験](../../unharness/test_runtime.py)では別の一時DBを使いました。実際の子プロセスに開始を1回記録させ、管理側が開始を保存する直前に応答を失わせました。非開示テーブルのない旧形式の台帳を更新し、同じ操作を4件並行再送。4件とも未決の `claimed` に戻り、開始記録は1件のままでした。通常の残り1枠は使用中で次の依頼は保留。別枠で復旧検査だけを実行できました。

~~~sh
python3 -B -m unittest discover -s unharness -p test_runtime.py -k test_upgrade_with_ambiguous_claim
~~~

### 実行と閲覧の失効を別々に観測

[別のJSON-RPCクライアントとCLI](observe_runtime.py)で台帳と子プロセスの起動を照合しました。Python 3.12.16、MCP SDK 1.29.0、プロトコル 2025-06-18で、実行権だけを取り消した後も閲覧できる元の結果を確認。続けて同じ登録を非開示にすると、両入口の再送・照会の4応答はすべて未登録と同じ `not_found` でした。閲覧を戻すと元の結果と一致し、この間の実起動は初回の1件だけでした。実際の利用者認証や応答時間の差は試験対象外です。

~~~sh
python3 -B experiments/independent/observe_runtime.py --ref HEAD
~~~

LiteQueueのDBを製品へ読み込む変換器は作っていません。実行台帳が欠落・巻き戻りした場合、旧受理先との併用、実機間の中断、外部精算はこの結果から判定できません。

[既存の隔離試行](../reuse/test_queue.py)では同時再送、入力競合、整理後の新規受付、実行枠と旧担当の遅着を確認済みです。上流の試験とUNHARNESSの試験は別々に記録し、製品の独立受入には算入しません。
