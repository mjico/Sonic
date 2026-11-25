#!/bin/bash
set -euo pipefail
cd /root/WSL2-Linux-Kernel
CFG=Microsoft/config-wsl
./scripts/config --file "$CFG" --enable CONFIG_NET_TEAM
./scripts/config --file "$CFG" --enable CONFIG_NET_TEAM_MODE_BROADCAST
./scripts/config --file "$CFG" --enable CONFIG_NET_TEAM_MODE_ROUNDROBIN
./scripts/config --file "$CFG" --enable CONFIG_NET_TEAM_MODE_RANDOM
./scripts/config --file "$CFG" --enable CONFIG_NET_TEAM_MODE_ACTIVEBACKUP
./scripts/config --file "$CFG" --enable CONFIG_NET_TEAM_MODE_LOADBALANCE
./scripts/config --file "$CFG" --enable CONFIG_NET_TEAM_MODE_LACP
make olddefconfig KCONFIG_CONFIG="$CFG"
echo "=== NET_TEAM after olddefconfig ==="
grep NET_TEAM "$CFG"
if ! grep -q '^CONFIG_NET_TEAM=y' "$CFG"; then
  echo KERNEL_BUILD_FAIL team not enabled
  exit 1
fi
if ! grep -q '^CONFIG_NET_TEAM_MODE_LACP=y' "$CFG"; then
  echo KERNEL_BUILD_FAIL lacp mode not enabled
  exit 1
fi
echo "=== resources ==="
nproc
free -h
JOBS=$(nproc)
make -j"$JOBS" KCONFIG_CONFIG="$CFG"
install -D -m 644 arch/x86/boot/bzImage /mnt/c/Users/mjico/wsl-kernel/bzImage-team
ls -lh /mnt/c/Users/mjico/wsl-kernel/bzImage-team
echo KERNEL_BUILD_OK
