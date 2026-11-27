#!/bin/bash
# 预设拓扑模板：双 Leaf 跨三层 VXLAN 大二层互通 (Underlay 路由 + Bridge + VNI 100)
set -euo pipefail

modprobe bridge 2>/dev/null || true
modprobe vxlan 2>/dev/null || true

echo '>>> 1. 清理同名旧节点并创建 VXLAN 实验网络命名空间 (vm1 / leaf1 / spine / leaf2 / vm2)...'
for ns in vm1 leaf1 spine leaf2 vm2; do
  pids=$(ip netns pids "$ns" 2>/dev/null || true)
  [ -n "$pids" ] && kill $pids 2>/dev/null || true
  rm -rf "/var/run/frr/$ns" "/etc/frr/$ns"
  ip netns del "$ns" 2>/dev/null || true
  ip netns add "$ns"
  ip netns exec "$ns" ip link set lo up
done

echo '>>> 2. 创建 veth 虚拟网线 (主机接入线 + Leaf-Spine Underlay 三层互联线)...'
ip link add vm1-eth0 type veth peer name leaf1-ac0
ip link set dev vm1-eth0 netns vm1
ip link set dev leaf1-ac0 netns leaf1

ip link add leaf1-ul0 type veth peer name spine-eth1
ip link set dev leaf1-ul0 netns leaf1
ip link set dev spine-eth1 netns spine

ip link add spine-eth2 type veth peer name leaf2-ul0
ip link set dev spine-eth2 netns spine
ip link set dev leaf2-ul0 netns leaf2

ip link add leaf2-ac0 type veth peer name vm2-eth0
ip link set dev leaf2-ac0 netns leaf2
ip link set dev vm2-eth0 netns vm2

echo '>>> 3. 配置 Underlay 三层路由与 MTU 1550 (打通两侧 VTEP 1.1.1.1 <-> 2.2.2.2)...'
for rns in leaf1 spine leaf2; do
  ip netns exec "$rns" sysctl -w net.ipv4.ip_forward=1 >/dev/null
  ip netns exec "$rns" sysctl -w net.ipv4.conf.all.rp_filter=0 >/dev/null
  ip netns exec "$rns" sysctl -w net.ipv4.conf.default.rp_filter=0 >/dev/null
done

ip netns exec leaf1 ip addr replace 1.1.1.1/32 dev lo
ip netns exec leaf1 ip link set dev leaf1-ul0 mtu 1550 up
ip netns exec leaf1 ip addr replace 172.16.1.2/30 dev leaf1-ul0
ip netns exec leaf1 ip route replace 2.2.2.2/32 via 172.16.1.1 dev leaf1-ul0

ip netns exec spine ip link set dev spine-eth1 mtu 1550 up
ip netns exec spine ip addr replace 172.16.1.1/30 dev spine-eth1
ip netns exec spine ip link set dev spine-eth2 mtu 1550 up
ip netns exec spine ip addr replace 172.16.2.1/30 dev spine-eth2
ip netns exec spine ip route replace 1.1.1.1/32 via 172.16.1.2 dev spine-eth1
ip netns exec spine ip route replace 2.2.2.2/32 via 172.16.2.2 dev spine-eth2

ip netns exec leaf2 ip addr replace 2.2.2.2/32 dev lo
ip netns exec leaf2 ip link set dev leaf2-ul0 mtu 1550 up
ip netns exec leaf2 ip addr replace 172.16.2.2/30 dev leaf2-ul0
ip netns exec leaf2 ip route replace 1.1.1.1/32 via 172.16.2.1 dev leaf2-ul0

echo '>>> 4. 配置 Leaf1 / Leaf2 二层网桥 br0 与 VXLAN 隧道口 vxlan100 (VNI 100, UDP 4789)...'
ip netns exec leaf1 ip link add name br0 type bridge
ip netns exec leaf1 ip link set dev br0 up
ip netns exec leaf1 ip link set dev leaf1-ac0 master br0
ip netns exec leaf1 ip link set dev leaf1-ac0 up
ip netns exec leaf1 ip link add vxlan100 type vxlan id 100 local 1.1.1.1 remote 2.2.2.2 dstport 4789
ip netns exec leaf1 ip link set dev vxlan100 master br0
ip netns exec leaf1 ip link set dev vxlan100 up

ip netns exec leaf2 ip link add name br0 type bridge
ip netns exec leaf2 ip link set dev br0 up
ip netns exec leaf2 ip link set dev leaf2-ac0 master br0
ip netns exec leaf2 ip link set dev leaf2-ac0 up
ip netns exec leaf2 ip link add vxlan100 type vxlan id 100 local 2.2.2.2 remote 1.1.1.1 dstport 4789
ip netns exec leaf2 ip link set dev vxlan100 master br0
ip netns exec leaf2 ip link set dev vxlan100 up

echo '>>> 5. 配置两端业务主机 VM1 / VM2 同网段大二层 IP (10.100.0.1/24 <-> 10.100.0.2/24)...'
ip netns exec vm1 ip link set dev vm1-eth0 up
ip netns exec vm1 ip addr replace 10.100.0.1/24 dev vm1-eth0
ip netns exec vm2 ip link set dev vm2-eth0 up
ip netns exec vm2 ip addr replace 10.100.0.2/24 dev vm2-eth0
ip netns exec vm1 ping -c 1 -W 2 10.100.0.2 >/dev/null 2>&1 || true

echo '[OK] 双 Leaf 跨三层 VXLAN (VNI 100) 大二层拓扑恢复完成！'
