#!/bin/bash
set -euo pipefail
mkdir -p /var/tmp/sonic
rm -f /var/tmp/sonic/docker-sonic-vs.gz
URL='https://sonic-build.azurewebsites.net/api/sonic/artifacts?branchName=master&platform=vs&target=target/docker-sonic-vs.gz'
echo "START $(date -Is)"
curl --http1.1 -L --fail --retry 5 --retry-all-errors --retry-delay 5 -o /var/tmp/sonic/docker-sonic-vs.gz "$URL"
ls -lh /var/tmp/sonic/docker-sonic-vs.gz
file /var/tmp/sonic/docker-sonic-vs.gz
echo "DOWNLOAD_OK"
