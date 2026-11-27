#!/bin/bash
# 数据中心典型 Overlay 场景模板：双 Leaf 跨三层 VXLAN 大二层互通 (Underlay 路由 + Bridge + VNI 100)
# 拓扑：
#   netns:vm1 (10.100.0.1/24) ── [leaf1: br0 + vxlan100 (VTEP 1.1.1.1)] ══(172.16.1.0/30)══ [spine: 纯三层路由] ══(172.16.2.0/30)══ [leaf2: br0 + vxlan100 (VTEP 2.2.2.2)] ── netns:vm2 (10.100.0.2/24)
# 特点：
#   1. 节点命名为 vm1 / leaf1 / spine / leaf2 / vm2，绝不误删用户现有的 sw / peer / test 等自定义拓扑节点；
#   2. spine 仅做纯三层 IP 转发 (1.1.1.1/32 <-> 2.2.2.2/32)，完全不感知内层 10.100.0.0/24；
#   3. Underlay 链路设置 MTU 1550，容纳外层 50 字节 VXLAN 封装头，使内层业务保持标准 1500 MTU 不分片。

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "$SCRIPT_DIR/load-lab-env.sh" ]]; then
  # shellcheck source=load-lab-env.sh
  source "$SCRIPT_DIR/load-lab-env.sh"
fi

modprobe bridge 2>/dev/null || true
modprobe vxlan 2>/dev/null || true

VXLAN_NODES=(vm1 leaf1 spine leaf2 vm2)

clean_all() {
  for ns in "${VXLAN_NODES[@]}"; do
    if ip netns list | awk '{print $1}' | grep -qx "$ns"; then
      pids=$(ip netns pids "$ns" 2>/dev/null || true)
      [ -n "$pids" ] && kill $pids 2>/dev/null || true
      rm -rf "/var/run/frr/$ns" "/etc/frr/$ns"
      ip netns del "$ns" 2>/dev/null || true
    fi
  done
}

cmd="${1:-setup}"
if [ "$cmd" = "clean" ]; then
  clean_all
  echo "[OK] 已清理 VXLAN Overlay 实验节点 (vm1, leaf1, spine, leaf2, vm2)。"
  exit 0
fi

clean_all
logger -t TOPO_BUILD ">>> [模板构建] 开始搭建双 Leaf 跨三层 VXLAN (VNI 100) 大二层互通拓扑..."

# 1. 创建 5 个网络命名空间并拉起回环口
for ns in "${VXLAN_NODES[@]}"; do
  ip netns add "$ns"
  ip netns exec "$ns" ip link set lo up
done

# 2. 创建物理连线 (veth pairs)：主机接入线 + Leaf-Spine Underlay 三层互联线
ip link add vm1-eth0 type veth peer name leaf1-ac0
ip link set vm1-eth0 netns vm1
ip link set leaf1-ac0 netns leaf1

ip link add leaf1-ul0 type veth peer name spine-eth1
ip link set leaf1-ul0 netns leaf1
ip link set spine-eth1 netns spine

ip link add spine-eth2 type veth peer name leaf2-ul0
ip link set spine-eth2 netns spine
ip link set leaf2-ul0 netns leaf2

ip link add leaf2-ac0 type veth peer name vm2-eth0
ip link set leaf2-ac0 netns leaf2
ip link set vm2-eth0 netns vm2

# 3. 配置 Underlay 三层网络 (MTU 1550 预留 50B VXLAN 封装开销) 与静态路由
for rns in leaf1 spine leaf2; do
  ip netns exec "$rns" sysctl -w net.ipv4.ip_forward=1 >/dev/null
  ip netns exec "$rns" sysctl -w net.ipv4.conf.all.rp_filter=0 >/dev/null
  ip netns exec "$rns" sysctl -w net.ipv4.conf.default.rp_filter=0 >/dev/null
done

# Leaf1 VTEP (1.1.1.1/32) <-> Spine (172.16.1.0/30)
ip netns exec leaf1 ip addr replace 1.1.1.1/32 dev lo
ip netns exec leaf1 ip link set dev leaf1-ul0 mtu 1550 up
ip netns exec leaf1 ip addr replace 172.16.1.2/30 dev leaf1-ul0
ip netns exec leaf1 ip route replace 2.2.2.2/32 via 172.16.1.1 dev leaf1-ul0

# Spine 核心三层转发 (打通两侧 VTEP Loopback 1.1.1.1 <-> 2.2.2.2)
ip netns exec spine ip link set dev spine-eth1 mtu 1550 up
ip netns exec spine ip addr replace 172.16.1.1/30 dev spine-eth1
ip netns exec spine ip link set dev spine-eth2 mtu 1550 up
ip netns exec spine ip addr replace 172.16.2.1/30 dev spine-eth2
ip netns exec spine ip route replace 1.1.1.1/32 via 172.16.1.2 dev spine-eth1
ip netns exec spine ip route replace 2.2.2.2/32 via 172.16.2.2 dev spine-eth2

# Leaf2 VTEP (2.2.2.2/32) <-> Spine (172.16.2.0/30)
ip netns exec leaf2 ip addr replace 2.2.2.2/32 dev lo
ip netns exec leaf2 ip link set dev leaf2-ul0 mtu 1550 up
ip netns exec leaf2 ip addr replace 172.16.2.2/30 dev leaf2-ul0
ip netns exec leaf2 ip route replace 1.1.1.1/32 via 172.16.2.1 dev leaf2-ul0

# 4. 在 Leaf1 / Leaf2 上创建二层网桥 br0 与 VXLAN 隧道口 vxlan100 (VNI 100, UDP 4789)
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

# 5. 配置两端业务主机 VM1 / VM2（处于同一大二层子网 10.100.0.0/24，无需配置网关即可跨三层二层直通）
ip netns exec vm1 ip link set dev vm1-eth0 up
ip netns exec vm1 ip addr replace 10.100.0.1/24 dev vm1-eth0

ip netns exec vm2 ip link set dev vm2-eth0 up
ip netns exec vm2 ip addr replace 10.100.0.2/24 dev vm2-eth0

# 触发一次跨隧道 Ping，预热 ARP 与 Bridge/VXLAN FDB 转发表
ip netns exec vm1 ping -c 1 -W 2 10.100.0.2 >/dev/null 2>&1 || true

logger -t TOPO_BUILD ">>> [模板就绪] VXLAN VNI 100 跨三层大二层拓扑搭建完成 (vm1 10.100.0.1 <-> vm2 10.100.0.2)"
echo "[OK] 双 Leaf 跨三层 VXLAN (VNI 100) 拓扑就绪：vm1(10.100.0.1) <-> leaf1(1.1.1.1) == spine == leaf2(2.2.2.2) <-> vm2(10.100.0.2)"
