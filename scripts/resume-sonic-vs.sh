#!/bin/bash
set -euo pipefail
URL='https://sonic-build.azurewebsites.net/api/sonic/artifacts?branchName=master&platform=vs&target=target/docker-sonic-vs.gz'
echo "RESUME $(date -Is)"
curl --http1.1 -L --fail --retry 5 --retry-delay 5 -C - -o /var/tmp/sonic/docker-sonic-vs.gz "$URL"
ls -lh /var/tmp/sonic/docker-sonic-vs.gz
file /var/tmp/sonic/docker-sonic-vs.gz
echo "DOWNLOAD_OK"
