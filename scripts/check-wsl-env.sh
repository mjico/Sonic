#!/bin/bash
set +e
echo "=== whoami ==="
whoami
echo "=== os ==="
. /etc/os-release
echo "$NAME $VERSION"
echo "=== init ==="
ps -p 1 -o comm=
echo "=== kernel ==="
uname -r
echo "=== team config ==="
if [ -r /proc/config.gz ]; then
  zcat /proc/config.gz | grep NET_TEAM
else
  echo "no /proc/config.gz"
fi
echo "=== modprobe team ==="
modprobe team
echo "modprobe_exit:$?"
lsmod | grep team
echo "=== docker ==="
command -v docker || echo no-docker
echo "=== disk ==="
df -h /
echo "=== wsl.conf ==="
if [ -f /etc/wsl.conf ]; then
  cat /etc/wsl.conf
else
  echo no-wsl-conf
fi
echo "=== users ==="
getent passwd | awk -F: '$3>=1000 && $3<65534 {print $1}'
