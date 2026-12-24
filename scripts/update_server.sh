#!/bin/sh
# Updates a systemd install (see the README): pulls the source, reinstalls it into the virtual environment and
# restarts the two services. Run from the source checkout, as the user who owns it; it uses sudo for the restart.
# Add --viewer to rebuild the video viewer too (when the pinned commit in the Dockerfile changed).
set -eu
cd "$(dirname "$0")/.."
git pull --ff-only
sudo /opt/ap-cloud/venv/bin/pip install --quiet .
sudo rm -rf /opt/ap-cloud/processors
sudo cp -R processors /opt/ap-cloud/processors
if [ "${1:-}" = "--viewer" ]; then
    built=$(mktemp -d)
    sh scripts/build_viewer.sh "$built/viewer"
    sudo rm -rf /opt/ap-cloud/viewer
    sudo cp -R "$built/viewer" /opt/ap-cloud/viewer
    rm -rf "$built"
fi
sudo systemctl restart ap-cloud ap-cloud-worker
systemctl --no-pager --lines=0 status ap-cloud ap-cloud-worker || true
