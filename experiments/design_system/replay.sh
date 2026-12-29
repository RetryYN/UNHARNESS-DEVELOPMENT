#!/usr/bin/env bash
# Fictional screens only. Builds in a temporary directory and removes it afterwards.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
: "${BROWSER_PATH:?Set BROWSER_PATH to an installed Chromium executable}"
python=${PYTHON:-python3}
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
export TMPDIR=$work
(cd "$here" && sha256sum --check --quiet inputs.txt)
cp -R "$here/sample" "$work/"
cp "$here"/{package.json,preview.jsx,routes.mjs,scan.mjs,browser.mjs,results.json} "$work/"
"$python" -B "$here/prepare.py" > "$work/registry.json"
cd "$work"
npm install --ignore-scripts --no-audit --no-fund --cache "$work/cache"
mkdir dist media
for target in app:sample/main.jsx preview:preview.jsx; do
    ./node_modules/.bin/esbuild "${target#*:}" --bundle --minify --define:process.env.NODE_ENV='"production"' \
        --outfile="dist/${target%%:*}.js"
done
# Unbranded, silent test patterns only.
for item in wide:320x180 tall:180x320; do
    name="media/test_${item%%:*}"
    source="testsrc2=size=${item#*:}:rate=10:duration=1"
    ffmpeg -loglevel error -nostdin -f lavfi -i "$source" -an -c:v libvpx -threads 1 "$name.webm"
    ffmpeg -loglevel error -nostdin -f lavfi -i "$source" -an -c:v libx264 -pix_fmt yuv420p -threads 1 "$name.mp4"
    ffmpeg -loglevel error -nostdin -f lavfi -i "$source" -frames:v 1 -c:v libwebp "$name.webp"
done
node scan.mjs
node browser.mjs
"$python" -B "$here/evidence.py" --run "$work"
