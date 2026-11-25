#!/bin/bash
set -x
killall teamd || true
sleep 0.2
ip netns exec sw ip link
echo '--- dmesg team ---'
dmesg | grep -i team | tail -n 30 || true
ip netns exec sw teamd -g -d -l stderr -t PortChannel0001 -c '{"device":"PortChannel0001","runner":{"name":"lacp","active":true,"fast_rate":true}}'
sleep 0.5
ip netns exec sw teamdctl PortChannel0001 port add sw-eth0 || true
echo '--- dmesg after add ---'
dmesg | tail -n 40
echo '--- links ---'
ip netns exec sw ip link
