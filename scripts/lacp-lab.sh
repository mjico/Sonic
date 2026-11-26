#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "$SCRIPT_DIR/load-lab-env.sh" ]]; then
  # shellcheck source=load-lab-env.sh
  source "$SCRIPT_DIR/load-lab-env.sh"
fi

killall teamd >/dev/null 2>&1 || true
sleep 0.2
ip netns del sw >/dev/null 2>&1 || true
ip netns del peer >/dev/null 2>&1 || true
ip netns add sw
ip netns add peer
ip link add sw-eth0 type veth peer name peer-eth0
ip link add sw-eth1 type veth peer name peer-eth1
ip link set sw-eth0 netns sw
ip link set sw-eth1 netns sw
ip link set peer-eth0 netns peer
ip link set peer-eth1 netns peer

# teamd requires member ports to be admin-down before enslaving
ip netns exec sw ip link set sw-eth0 down
ip netns exec sw ip link set sw-eth1 down
ip netns exec peer ip link set peer-eth0 down
ip netns exec peer ip link set peer-eth1 down

ip netns exec sw teamd -d -t PortChannel0001 -c '{"device":"PortChannel0001","runner":{"name":"lacp","active":true,"fast_rate":true,"min_ports":1}}'
ip netns exec peer teamd -d -t pc0 -c '{"device":"pc0","runner":{"name":"lacp","active":true,"fast_rate":true,"min_ports":1}}'
ip netns exec sw ip link set PortChannel0001 up
ip netns exec peer ip link set pc0 up
ip netns exec sw teamdctl PortChannel0001 port config update sw-eth0 '{"lacp_key":1001,"link_watch":{"name":"ethtool"}}'
ip netns exec sw teamdctl PortChannel0001 port add sw-eth0
ip netns exec sw teamdctl PortChannel0001 port config update sw-eth1 '{"lacp_key":1001,"link_watch":{"name":"ethtool"}}'
ip netns exec sw teamdctl PortChannel0001 port add sw-eth1
ip netns exec peer teamdctl pc0 port config update peer-eth0 '{"lacp_key":1,"link_watch":{"name":"ethtool"}}'
ip netns exec peer teamdctl pc0 port add peer-eth0
ip netns exec peer teamdctl pc0 port config update peer-eth1 '{"lacp_key":1,"link_watch":{"name":"ethtool"}}'
ip netns exec peer teamdctl pc0 port add peer-eth1

ok=0
for i in $(seq 1 40); do
  if ip netns exec sw teamdctl PortChannel0001 state dump | grep -q '"selected": true'; then
    ok=1
    break
  fi
  sleep 1
done
echo "===== SW ====="
ip netns exec sw teamdctl PortChannel0001 state view
echo "===== PEER ====="
ip netns exec peer teamdctl pc0 state view
if [ "$ok" = 1 ]; then
  echo LACP_SELECTED
else
  echo LACP_NOT_SELECTED
  exit 1
fi
