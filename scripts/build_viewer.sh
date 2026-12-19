#!/bin/sh
# Builds the video viewer (source is in AP_CameraGimbal, not vendored here) at the commit the Dockerfile pins
# and copies it to the directory given (default /opt/ap-fileserver/viewer; point APFS_VIEWER_DIR at it).
# Needs git, node and npm (Node 22 or later).
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
dest=${1:-/opt/ap-fileserver/viewer}
repo=$(sed -n 's/^ARG VIEWER_REPO=//p' "$here/Dockerfile")
commit=$(sed -n 's/^ARG VIEWER_COMMIT=//p' "$here/Dockerfile")
[ -n "$repo" ] && [ -n "$commit" ] || { echo "cannot read VIEWER_REPO / VIEWER_COMMIT from the Dockerfile" >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
git init -q .
git remote add origin "$repo"
git fetch -q --depth 1 origin "$commit"
git checkout -q FETCH_HEAD
cd tools/viewer
npm ci --no-audit --no-fund
VIEWER_BASE_PATH=/viewer/ npm run build
rm -rf "$dest"
mkdir -p "$dest"
cp -R dist/. "$dest"/
echo "viewer built into $dest (commit $commit)"
