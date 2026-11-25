#!/bin/bash
set -x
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
ip netns exec sw ip link set sw-eth0 up
ip netns exec sw ip link set sw-eth1 up
ip netns exec peer ip link set peer-eth0 up
ip netns exec peer ip link set peer-eth1 up
ip netns exec sw ip -d link show
echo '--- start sw teamd with ports in config ---'
ip netns exec sw timeout 4 teamd -g -l stderr -t PortChannel0001 -c '{"device":"PortChannel0001","runner":{"name":"lacp","active":true,"fast_rate":true},"link_watch":{"name":"ethtool"},"ports":{"sw-eth0":{},"sw-eth1":{}}}' || true
