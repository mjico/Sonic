#!/bin/bash
# Build a private teamd/libteam into /opt/libteam-dev. Does not overwrite /usr/bin/teamd.
set -euo pipefail

SRC_WIN=/mnt/d/AI_Proj/Sonic/src/libteam
SRC=/root/src/libteam
PREFIX=/opt/libteam-dev
STAMP="sonic-lab-$(date +%Y%m%d)"

if [[ ! -d "$SRC_WIN/.git" ]]; then
  echo "FAIL: $SRC_WIN is missing. Clone libteam first."
  exit 2
fi

apt-get install -y \
  autoconf automake libtool pkg-config \
  libjansson-dev libdaemon-dev libdbus-1-dev \
  libnl-3-dev libnl-genl-3-dev libnl-cli-3-dev libnl-route-3-dev

mkdir -p /root/src
rm -rf "$SRC"
mkdir -p "$SRC"
tar -C "$SRC_WIN" --exclude .git -cf - . | tar -C "$SRC" -xf -
cd "$SRC"
# Windows checkout may have CRLF; WSL git clone of that repo still needs LF for autotools.
find . -type f \( -name '*.c' -o -name '*.h' -o -name '*.am' -o -name '*.ac' -o -name '*.in' -o -name '*.sh' \) \
  -exec sed -i 's/\r$//' {} +

# Visible marker so we can tell this binary from Ubuntu 1.31
sed -i "s/This program is not intended to be run as root./This program is not intended to be run as root. [$STAMP]/" teamd/teamd.c

./autogen.sh
./configure --prefix="$PREFIX" --disable-silent-rules
make -j"$(nproc)"
make install

echo "==== BUILD_OK $STAMP ===="
echo "system:  $(/usr/bin/teamd --version 2>&1 | head -n 1)"
echo "private: $PREFIX/bin/teamd"
"$PREFIX/bin/teamd" --version | head -n 1
ldd "$PREFIX/bin/teamd" | grep libteam
strings "$PREFIX/bin/teamd" | grep -F "$STAMP" || true
echo "RUN with:"
echo "  export PATH=$PREFIX/bin:\$PATH"
echo "  export LD_LIBRARY_PATH=$PREFIX/lib:\$LD_LIBRARY_PATH"
echo "  which teamd"
echo "  teamd --version"
