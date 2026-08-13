#!/bin/bash
# Deploy KPAB.FM to Pi
# Usage: ./deploy.sh
#
# Requires: SSH key auth or sshpass configured externally
# Set PI_HOST to override the default target
# Canonical production path lives inside pibulus-os.

PI="${PI_HOST:-pibulus@pibulus.local}"
DEST="/home/pibulus/pibulus-os/www/html/kpab"

echo "Deploying to $PI:$DEST..."

# v4 (2026-08-13): single-file app — index.html is the whole deck,
# vendor/ holds self-hosted butterchurn. The old js/ css/ split is gone.
ssh $PI "mkdir -p $DEST/vendor" 2>/dev/null

scp index.html sw.js manifest.json offline.html $PI:$DEST/ &&
scp vendor/*.js $PI:$DEST/vendor/ &&
scp assets/icon-192.png assets/icon-512.png $PI:$DEST/

if [ $? -eq 0 ]; then
  echo "Deployed!"
else
  echo "Deploy failed!"
  exit 1
fi
