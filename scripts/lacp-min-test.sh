#!/bin/bash
# Two-node LACP: sw and peer, two veths each, teamd lacp runner.
# Pass: both ports on sw are selected. Then drop one link and that port drops out.
set -euo pipefail

if ! zcat /proc/config.gz 2>/dev/null | grep -q '^CONFIG_NET_TEAM=y'; then
  echo "FAIL: this kernel has no team driver (CONFIG_NET_TEAM is off)."
  echo "Finish the WSL kernel build, point .wslconfig at bzImage-team, then: wsl --shutdown"
  exit 2
fi

cleanup() {
  teamd -k -t po-sw >/dev/null 2>&1 || true
  teamd -k -t po-peer >/dev/null 2>&1 || true
  ip netns del sw >/dev/null 2>&1 || true
  ip netns del peer >/dev/null 2>&1 || true
  ip link del sw-eth0 >/dev/null 2>&1 || true
  ip link del sw-eth1 >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup
trap cleanup EXIT

ip netns add sw
ip netns add peer
ip link add sw-eth0 type veth peer name peer-eth0
ip link add sw-eth1 type veth peer name peer-eth1
ip link set sw-eth0 netns sw
ip link set sw-eth1 netns sw
ip link set peer-eth0 netns peer
ip link set peer-eth1 netns peer

for ns in sw peer; do
  ip netns exec "$ns" ip link set lo up
done

start_side() {
  local ns="$1" dev="$2" p0="$3" p1="$4"
  ip netns exec "$ns" ip link set "$p0" down
  ip netns exec "$ns" ip link set "$p1" down
  ip netns exec "$ns" teamd -d -t "$dev" -c "{\"device\":\"${dev}\",\"runner\":{\"name\":\"lacp\",\"active\":true,\"fast_rate\":true},\"link_watch\":{\"name\":\"ethtool\"},\"ports\":{\"${p0}\":{},\"${p1}\":{}}}"
  ip netns exec "$ns" ip link set "$p0" up
  ip netns exec "$ns" ip link set "$p1" up
}

start_side sw po-sw sw-eth0 sw-eth1
start_side peer po-peer peer-eth0 peer-eth1

dump_selected() {
  ip netns exec sw teamdctl po-sw state dump
}

echo "waiting for LACP select..."
ok=0
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
  if dump_selected | python3 -c '
import json,sys
d=json.load(sys.stdin)
ports=d.get("ports",{})
sel={n: bool(p.get("runner",{}).get("selected")) for n,p in ports.items()}
print(sel)
sys.exit(0 if sel=={"sw-eth0": True, "sw-eth1": True} else 1)
'; then
    ok=1
    break
  fi
  sleep 1
done

if [ "$ok" != 1 ]; then
  echo "FAIL: ports were not both selected"
  dump_selected || true
  exit 1
fi
echo "PASS: both members selected"

echo "drop sw-eth0"
ip netns exec sw ip link set sw-eth0 down
sleep 3
dump_selected | python3 -c '
import json,sys
d=json.load(sys.stdin)
ports=d["ports"]
eth0=bool(ports["sw-eth0"]["runner"].get("selected"))
eth1=bool(ports["sw-eth1"]["runner"].get("selected"))
print({"sw-eth0": eth0, "sw-eth1": eth1})
sys.exit(0 if (not eth0) and eth1 else 1)
'
echo "PASS: down member deselected, other member still selected"
