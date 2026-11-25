#!/bin/bash
ip netns exec sw teamd -k -t PortChannel0001 || true
ip netns exec peer teamd -k -t pc0 || true
sleep 0.4
ip netns exec sw ip link set sw-eth0 down || true
ip netns exec sw ip link set sw-eth1 down || true
ip netns exec peer ip link set peer-eth0 down || true
ip netns exec peer ip link set peer-eth1 down || true
ip netns exec sw teamd -g -l stderr -t PortChannel0001 -c '{"device":"PortChannel0001","runner":{"name":"lacp","active":true,"fast_rate":true,"min_ports":1}}' > /tmp/teamd-sw.log 2>&1 &
echo $! > /tmp/teamd-sw.pid
sleep 0.8
ip netns exec sw teamdctl PortChannel0001 port config update sw-eth0 '{"lacp_key":1001,"link_watch":{"name":"ethtool"}}'
ip netns exec sw teamdctl PortChannel0001 port add sw-eth0
sleep 3
echo '--- log ---'
cat /tmp/teamd-sw.log
echo '--- dev ---'
ip netns exec sw cat /proc/net/dev
kill $(cat /tmp/teamd-sw.pid) || true
echo DONE
