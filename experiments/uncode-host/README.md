# 隔離した T3 Code ホストで往復を試す

公開されている [T3 Code v0.1.18](https://github.com/pingdotgg/t3code/tree/v0.1.18) を新しい一時フォルダで起動し、合成の作業1件だけを使って UNCODE への切替と復帰を確認する手順です。利用者のサーバー、ホーム、認証情報は使いません。

## 構成

| ファイル | 役割 |
| --- | --- |
| [fixture.mjs](fixture.mjs) | 合成の作業の投入、DB の照合、接続先の確認、エラー表示の制限 |
| [trial.mjs](trial.mjs) | 隔離ホストの準備と、ブラウザでの往復 |
| [cleanup.mjs](cleanup.mjs) | 先に起きた失敗を隠さず、ブラウザとサーバーを片付ける |

## オフラインで動く試験

```sh
node --test experiments/uncode-host/*.test.mjs
```

試験専用の小さなメモリ内 DB を使います。T3 Code の実際の DB 定義との互換性や、サーバーの起動は確認しません。

## 隔離ホストで試す

Windows、Git、Node.js、Corepack、Microsoft Edge が必要です。T3 Code の対象版が指定する Node.js の版に合わせてください。Edge 以外は環境変数 `BROWSER_CHANNEL` で指定できます。ソースと依存を取得するため通信します。

使い捨ての PowerShell を開き、リポジトリのルートで実行します。試験ごとに新しい一時フォルダを使います。

~~~powershell
$repo = (Get-Location).Path
$d = Join-Path $env:TEMP ("uch-" + [guid]::NewGuid().ToString("N").Substring(0,10))
$tree = Join-Path $d 't3'
git clone --depth 1 --branch v0.1.18 https://github.com/pingdotgg/t3code.git $tree
if ($LASTEXITCODE) { throw '取得失敗' }
Copy-Item experiments/uncode-host/trial.mjs,experiments/uncode-host/fixture.mjs,experiments/uncode-host/cleanup.mjs,experiments/uncode-host/package.json $d
npm.cmd install --prefix $d --ignore-scripts --no-audit --no-fund --cache "$d/cache"
if ($LASTEXITCODE) { throw '試験依存の取得失敗' }
$env:USERPROFILE=$d
$env:HOME=$d
$env:APPDATA="$d/roaming"
$env:LOCALAPPDATA="$d/local"
$env:PNPM_HOME="$d/pnpm"
$env:TEMP="$d/tmp"
$env:TMP=$env:TEMP
[void][IO.Directory]::CreateDirectory($env:TEMP)
$env:CI='true'
$env:T3CODE_TELEMETRY_ENABLED='false'
$env:T3CODE_HOME="$d/state"
$env:T3CODE_WEB_SOURCEMAP='0'
Set-Location $tree
corepack.cmd pnpm --filter 't3...' --filter '@t3tools/web...' --filter . install --ignore-scripts --frozen-lockfile --store-dir "$d/store"
if ($LASTEXITCODE) { throw 'T3 Code の依存の取得失敗' }
node "$d/trial.mjs" prepare
if ($LASTEXITCODE) { throw '準備失敗' }
Set-Location "$tree/apps/web"
.\node_modules\.bin\vp.cmd build
if ($LASTEXITCODE) { throw '標準版の組立て失敗' }
Copy-Item -LiteralPath dist -Destination "$d/standard" -Recurse
$ids=Get-Content -Raw "$d/target.json" | ConvertFrom-Json
Set-Location $repo
node uncode/assemble.mjs $tree $ids[0] $ids[1] $ids[2]
if ($LASTEXITCODE) { throw 'UNCODE の組込み失敗' }
Set-Location "$tree/apps/web"
.\node_modules\.bin\vp.cmd build
if ($LASTEXITCODE) { throw '組込み版の組立て失敗' }
node "$d/trial.mjs" check
if ($LASTEXITCODE) { throw "往復試験失敗 ($LASTEXITCODE)" }
~~~

終了後は PowerShell を閉じ、今回作った一時フォルダだけを確認して削除します。

## 確認する条件

1. 一覧と詳細に同じ作業と、観測が古いという警告が出る。元の画面に戻ると未送信の目印が残る。
2. サーバーを止めると一覧と詳細の内容が消える。目印と DB の状態は残る。
3. 再起動後、ページを読み直さなくても一覧と詳細が戻る。読み直しても同じ作業が出る。
4. 標準版の Web に戻すと UNCODE の起動ボタンが消え、同じ作業と目印が残る。
5. 往復の前後で、プロバイダーのセッションとメッセージは0件、実行は同じ1件のままになる。

`check` の終了値は次のとおりです。

| 終了値 | 意味 |
| ---: | --- |
| 0 | すべて合格 |
| 1 | 30秒以内の自動再接続か、一覧の復帰を確認できない |
| 2 | 往復中の検査か、後片付けに失敗 |

ホストは再接続に失敗するほど次の試行までの間隔を延ばす場合があります。終了値1だけで「復帰しない」とは判断せず、待ち時間も調べてください。

## 隔離の範囲と限界

- 試験ホストには子プロセスの起動を許可しません。組込みプロバイダーは無効にします。
- 端末共通の管理ポリシーの確認と、起動に必要なネイティブモジュールは許可します。
- ブラウザの外部 HTTP 通信は遮断します。WebSocket は遮断の対象外です。試験ホスト宛ての通信は、件数と目印の有無だけを数えます。
- 起動失敗時はエラー名だけを出力します。接続用の URL や利用者のパスは出力しません。
- T3 Code の内部の表に合成データを直接入れるため、別の版では動かない可能性があります。利用者の DB には使わないでください。
- この公開用の構成を実ホストで通した記録は、まだありません。実アカウント、実プロバイダー、課金、送信、デスクトップ版の操作は対象外です。
