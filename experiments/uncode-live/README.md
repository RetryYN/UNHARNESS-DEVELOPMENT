# UNCODE の読取り購読を隔離した T3 Code で試す

公開されている [T3 Code v0.1.18](https://github.com/pingdotgg/t3code/tree/v0.1.18) の購読処理に合成データを渡し、遅れた通知、切断、再起動でも古い状態に戻らないことを確認します。

## 構成

- [host.mjs](host.mjs) は端末内の自動割当ポートに概要の購読1種類だけを登録します。案件、作業、通知は合成です。更新は親プロセスから指示します。
- [client.mjs](client.mjs) は受信した概要を UNCODE の表示部品に渡します。返信、停止、予約の通信は登録しません。
- [run.mjs](run.mjs) は空のプロファイルの Microsoft Edge で、通信と画面を検査します。

## オフラインで動く試験

```sh
node --test experiments/uncode-live/live.test.mjs
```

3つのファイルから処理を取り出し、模擬の入出力で動かします。T3 Code、WebSocket、実際の DOM は使いません。

## 確認する条件

| 段階 | 期待する結果 |
| --- | --- |
| 開始 | 同期が完了し、位置1を実行中と表示 |
| 更新 | 位置2で完了。遅れて届いた位置1や、別の作業の位置3で実行中に戻らない |
| 切断 | 内容を消して接続の案内を表示。古い通知を再配達しても空のまま |
| 再接続 | 位置3の詳細を復元。2画面で位置4を受信し、切断中の位置5は復帰時に取得 |
| 同じ台帳で再起動 | 位置1に巻き戻った場合は空のまま。位置5から始まれば復元し、位置6を受信 |
| 別の台帳 | 新しい台帳の位置1を受理。失効後は表示領域と起動ボタンを取り除く |
| 概要なし | 同期の完了や更新だけでは何も表示しない |

位置は台帳ごとに比べます。接続の世代と台帳の世代は別に扱います。

## 隔離環境で試す

Windows、Git、Node.js、Corepack、Microsoft Edge が必要です。T3 Code の対象版が指定する Node.js の版に合わせてください。直接の依存の版は [package.json](package.json) にあります。ソースと依存を取得するため通信します。

使い捨ての PowerShell を開き、リポジトリのルートで実行します。

~~~powershell
$d = Join-Path $env:TEMP ("uncode-live-" + [guid]::NewGuid().ToString("N"))
$tree = Join-Path $d 't3'
git clone --depth 1 --branch v0.1.18 https://github.com/pingdotgg/t3code.git $tree
if ($LASTEXITCODE) { throw '取得失敗' }
node uncode/assemble.mjs $tree east demo same
if ($LASTEXITCODE) { throw 'UNCODE の組込み失敗' }
Copy-Item experiments/uncode-live/run.mjs,experiments/uncode-live/package.json $d
npm.cmd install --prefix $d --ignore-scripts --no-audit --no-fund --cache "$d/cache"
if ($LASTEXITCODE) { throw '試験依存の取得失敗' }
Copy-Item experiments/uncode-live/host.mjs "$tree/apps/server/uncode-host.mjs"
Copy-Item experiments/uncode-live/client.mjs "$tree/packages/client-runtime/uncode-client.mjs"
$env:HOME=$d
$env:USERPROFILE=$d
$env:APPDATA="$d/roaming"
$env:LOCALAPPDATA="$d/local"
$env:PNPM_HOME="$d/pnpm"
$env:TEMP="$d/tmp"
$env:TMP=$env:TEMP
[void][IO.Directory]::CreateDirectory($env:TEMP)
$env:T3CODE_HOME="$d/state"
$env:T3CODE_TELEMETRY_ENABLED='false'
$env:CI='true'
Set-Location -LiteralPath $tree
corepack.cmd pnpm --filter 't3...' --filter '@t3tools/client-runtime...' install --ignore-scripts --frozen-lockfile --store-dir "$d/store"
if ($LASTEXITCODE) { throw 'T3 Code の依存の取得失敗' }
& "$d/node_modules/.bin/esbuild.cmd" packages/client-runtime/uncode-client.mjs --bundle --platform=browser --outfile="$d/client.js"
if ($LASTEXITCODE) { throw '組立て失敗' }
node "$d/run.mjs"
if ($LASTEXITCODE) { throw '購読試験失敗' }
~~~

終了後は PowerShell を閉じ、今回作った一時フォルダだけを確認して削除します。

## 限界

- 接続の世代と再購読の時機は試験側で決めます。T3 Code の画面による自動再接続は、[隔離ホストの試験](../uncode-host/README.md)で確認します。
- この公開用の構成を実ブラウザで通した記録は、まだありません。
- 認証、実プロバイダー、利用者の作業、別の版の T3 Code は対象外です。利用者の環境を試験のために止めないでください。
