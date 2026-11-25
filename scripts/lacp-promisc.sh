#!/bin/bash
set -euo pipefail
echo before
ip netns exec sw cat /sys/class/net/sw-eth0/statistics/rx_packets
ip netns exec sw ip link set sw-eth0 promisc on
ip netns exec sw ip link set sw-eth1 promisc on
ip netns exec peer ip link set peer-eth0 promisc on
ip netns exec peer ip link set peer-eth1 promisc on
sleep 3
echo after
ip netns exec sw cat /sys/class/net/sw-eth0/statistics/rx_packets
ip netns exec sw teamdctl PortChannel0001 state view
